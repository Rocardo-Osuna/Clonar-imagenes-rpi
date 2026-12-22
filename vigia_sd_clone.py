#!/usr/bin/env python3
"""
vigia_sd_clone.py — Crea una imagen replicable de la SD de la Raspberry Pi VigIA.

Flujo:
  1. Preflight: detecta WSL2; si falta, ofrece activarlo (UAC + reinicio con reanudacion).
  2. El usuario elige la SD (nunca se permite el disco de Windows) y la carpeta destino.
  3. Automatico: wsl --mount -> pv (volcado con progreso) -> pishrink (encoge, -Z opcional)
  4. Verificacion del .img y desmontado seguro.

Requisitos: Windows10/11 + Python3 (tkinter incluido). Corre como Administrador.
Solo stdlib (subprocess, tkinter, ctypes, json, threading...).
"""

import argparse
import ctypes
import datetime
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_NAME = "vigia_sd_clone"
VERSION = "1.0.0"
PISHRINK_URL = "https://raw.githubusercontent.com/Drewsif/PiShrink/master/pishrink.sh"
# ---------------------------------------------------------------- rutas base
def _base_dir():
    """Carpeta de trabajo del programa: al lado del .exe si esta congelado
    (PyInstaller), o al lado del .py si corre como script."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _work_dir():
    """Base si es escribible; si no (p. ej. Program Files), el temp de usuario."""
    try:
        probe = os.path.join(_base_dir(), ".wtest")
        with open(probe, "w"):
            pass
        os.remove(probe)
        return _base_dir()
    except OSError:
        import tempfile
        return tempfile.gettempdir()


BASE_DIR = _base_dir()
WORK_DIR = _work_dir()
STATE_FILE = os.path.join(BASE_DIR, "sdclone_state.json")
PISHRINK_LOCAL = os.path.join(BASE_DIR, "pishrink.sh")
APT_DEPS = "pv parted e2fsprogs xz-utils dosfstools wget"


# ---------------------------------------------------------------- utilidades

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def elevate_and_relaunch():
    """Relanza este script con elevacion UAC. Devuelve True si se relanzo."""
    params = " ".join(f'"{a}"' for a in sys.argv)
    try:
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params, None, 1)
        return True
    except Exception:
        return False


def decode_wsl(data: bytes) -> str:
    """wsl.exe emite UTF-16LE cuando su salida va por tuberia."""
    if not data:
        return ""
    if b"\x00" in data:
        try:
            return data.decode("utf-16-le", errors="replace")
        except Exception:
            pass
    return data.decode("utf-8", errors="replace")


def run(cmd, timeout=None, check=False):
    """Ejecuta y devuelve CompletedProcess con stdout/stderr ya decodificados."""
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    out = decode_wsl(p.stdout)
    err = decode_wsl(p.stderr)
    if check and p.returncode != 0:
        raise RuntimeError(f"comando fallo ({p.returncode}): {' '.join(cmd)}\n{err or out}")
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def ps(cmd):
    """Ejecuta PowerShell -NoProfile -Command y devuelve (rc, stdout, stderr)."""
    p = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", errors="replace"), p.stderr.decode("utf-8", errors="replace")


def to_wsl(win_path: str) -> str:
    """C:\\Users\\x\\a.img -> /mnt/c/Users/x/a.img"""
    win_path = win_path.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", win_path):
        return "/mnt/" + win_path[0].lower() + win_path[2:]
    return win_path


def state_load():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def state_save(d):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f)
    except Exception:
        pass


def state_clear():
    try:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
    except Exception:
        pass


# ---------------------------------------------------------------- preflight WSL

def wsl_exe_present():
    return shutil.which("wsl") is not None


def wsl_status():
    """Devuelve: (estado, detalle) con estado en:
       'ready' | 'v1' | 'not_installed' | 'no_distro' | 'unknown'
    """
    if not wsl_exe_present():
        return "not_installed", "wsl.exe no encontrado"
    try:
        st = run(["wsl", "--status"], timeout=30)
        txt = (st.stdout + st.stderr)
    except Exception as e:
        return "unknown", str(e)
    if "no está instalado" in txt or "is not installed" in txt:
        return "not_installed", "WSL no instalado"
    lv = run(["wsl", "-l", "-v"], timeout=30)
    listing = lv.stdout + lv.stderr
    distros = [ln for ln in listing.splitlines() if ln.strip() and not ln.upper().startswith("NAME")]
    has_distro = any(re.search(r"\bStopped\b|\bRunning\b", ln) for ln in distros)
    ver2 = re.search(r"[Vv]ersi[óo]n predeterminada:\s*2|Default Version:\s*2", txt)
    ver1 = re.search(r"[Vv]ersi[óo]n predeterminada:\s*1|Default Version:\s*1", txt)
    if ver2 and has_distro:
        return "ready", "WSL2 + distro listos"
    if ver2 and not has_distro:
        return "no_distro", "WSL2 instalado sin distribucion Linux"
    if ver1:
        return "v1", "WSL instalado pero en version 1"
    if has_distro:
        return "ready", "distribucion presente"
    return "unknown", txt.strip()[:200] or "estado indeterminado"


def virtualization_ok():
    rc, out, err = ps("(Get-CimInstance Win32_ComputerSystem).HypervisorPresent")
    if "True" in out:
        return True, "hipervisor presente (VT-x/AMD-V activo)"
    rc2, out2, _ = ps("(Get-CimInstance Win32_Processor).VirtualizationFirmwareEnabled")
    if "True" in out2:
        return True, "virtualizacion habilitada en BIOS"
    return False, "virtualizacion NO habilitada — activa VT-x/SVM en la BIOS"


def reboot_pending():
    try:
        import winreg
        winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending")
        return True
    except OSError:
        pass
    try:
        import winreg
        k = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update")
        winreg.QueryValueEx(k, "RebootRequired")
        return True
    except OSError:
        pass
    return False


def activate_wsl():
    """Ejecuta wsl --install (elevado). Lanza PowerShell elevado y devuelve el Popen."""
    ps_cmd = "wsl --install --no-distribution"
    import ctypes.wintypes
    return ctypes.windll.shell32.ShellExecuteW(
        None, "runas", "powershell.exe",
        f'-NoProfile -Command "{ps_cmd}"', None, 1)


def install_distro_interactive():
    """Abre una consola elevada para que el usuario complete `wsl --install -d Ubuntu`."""
    ctypes.windll.shell32.ShellExecuteW(
        None, "runas", "powershell.exe",
        '-NoProfile -Command "wsl --install -d Ubuntu"', None, 1)


# ---------------------------------------------------------------- discos

def list_disks():
    """Lista discos fisicos con datos para elegir la SD."""
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$sys=(Get-Partition -DriveLetter C).DiskNumber;"
        "Get-CimInstance Win32_DiskDrive | ForEach-Object {"
        " $n=$_.Index;"
        " $parts=@();"
        " Get-Partition -DiskNumber $n | ForEach-Object {"
        "   $parts += [PSCustomObject]@{Letter=$_.DriveLetter; Size=$_.Size; Type=$_.Type} };"
        " $sz=(Get-Disk -Number $n -ErrorAction SilentlyContinue).Size;"
        " if(-not $sz){$sz=$_.Size};"
        " [PSCustomObject]@{"
        "   Number=$n; Model=$_.Model; Size=$sz; Bus=$_.InterfaceType;"
        "   Removable=($_.MediaType -like '*Removable*');"
        "   IsSystem=($n -eq $sys); Parts=$parts } } | ConvertTo-Json -Compress -Depth 5"
    )
    rc, out, err = ps(script)
    if rc != 0 or not out.strip():
        return []
    try:
        # -Depth5 en el script: sin el, PowerShell serializa las particiones
        # como strings (limite de profundidad por defecto =2).
        data = json.loads(out)
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    # descartar: dispositivos fantasma (lector con ranura vacia:0 bytes) y el
    # disco del sistema (nunca es fuente valida para clonar). Nota: aunque este
    # filtro fallara, _on_start vuelve a validar IsSystem (doble guardia).
    return [d for d in data
            if int(d.get("Size") or 0) > 0 and not d.get("IsSystem")]


def disk_fingerprint(d):
    """Senales de que es la SD de la Pi: no es el sistema, <=130 GB, >=2 particiones."""
    parts = d.get("Parts") or []
    if isinstance(parts, dict):
        parts = [parts]
    # defensa: si PowerShell serializo las particiones como strings (falta de
    # profundidad en JSON), descartar en vez de romper el parseo.
    parts = [p for p in parts if isinstance(p, dict)]
    d["_parts"] = parts
    try:
        gb = int(d.get("Size") or 0) / (1024 ** 3)
    except Exception:
        gb = 0
    d["_gb"] = gb
    flags = []
    if d.get("Removable") or str(d.get("Bus", "")).upper() in ("USB", "SD", "MMC"):
        flags.append("removible")
    if len(parts) >= 2 and not d.get("IsSystem") and gb <= 130:
        flags.append("posible SD Pi")
    d["_flags"] = flags
    d["_letters"] = [p.get("Letter") for p in parts if p.get("Letter")]
    return d


# ---------------------------------------------------------------- WSL: montar/volumen

def wsl_unmount():
    return run(["wsl", "--unmount"], timeout=60)


def wsl_mount(disk_number):
    wsl_unmount()
    # Si el disco quedo Offline (paso comun tras un montaje fallido o una
    # extraccion en caliente), traerlo online antes de adjuntarlo.
    try:
        ps(f"Set-Disk -Number {disk_number} -IsOffline $false")
    except Exception:
        pass
    # --bare: adjunta el disco como /dev/sdX en WSL SIN montar sus particiones
    # (lectura cruda para el volcado). NO existe --physical (error Wsl/E_INVALIDARG).
    r = run(["wsl", "--mount", "--bare", f"\\\\.\\PhysicalDrive{disk_number}"], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"wsl --mount fallo: {r.stderr or r.stdout}")
    return True


def wsl_root(bash_cmd, timeout=None):
    """Ejecuta un comando bash en WSL como root (sin password).

    IMPORTANTE: los comandos se escriben en un FICHERO .sh y se invocan como
    `bash fichero.sh` — pasarlos como argumento de `bash -c` a traves de wsl.exe
    corrompe comillas/asignaciones en comandos largos (observado en pruebas).
    El fichero se escribe con newline='\n' para evitar CRLF de Windows.
    """
    path = os.path.join(WORK_DIR, ".wsl_cmd.sh")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(bash_cmd.rstrip("\n") + "\n")
    return run(["wsl", "-u", "root", "--", "bash", to_wsl(path)], timeout=timeout)


def wsl_find_device(size_bytes):
    """Devuelve /dev/sdX dentro de WSL para el disco de ese tamano exacto."""
    r = wsl_root("lsblk -J -b -o NAME,SIZE,TYPE 2>/dev/null")
    try:
        data = json.loads(r.stdout)
    except Exception:
        return None, "lsblk sin salida"
    cands = []
    for dev in data.get("blockdevices", []):
        if dev.get("type") == "disk" and int(dev.get("size") or 0) == int(size_bytes):
            cands.append("/dev/" + dev["name"])
    if len(cands) == 1:
        return cands[0], ""
    if not cands:
        return None, "no se encontro el dispositivo montado en WSL"
    return None, "dispositivos ambiguos: " + ", ".join(cands)


def wsl_ensure_deps(log):
    chk = wsl_root(
        "command -v pv && command -v resize2fs && command -v e2fsck && command -v losetup && command -v mkfs.vfat")
    if chk.returncode == 0:
        return True
    log("instalando dependencias en WSL (pv, e2fsprogs, parted, dosfstools, xz)...")
    r = wsl_root(f"apt-get update -qq && apt-get install -y -qq {APT_DEPS}", timeout=900)
    if r.returncode != 0:
        log("ERROR apt-get: " + (r.stderr or r.stdout)[-800:])
        return False
    log("dependencias listas")
    return True


def ensure_pishrink(log):
    """Devuelve la ruta WSL de pishrink.sh (cache local, copia embebida en el
    exe, o descarga — en ese orden)."""
    if os.path.exists(PISHRINK_LOCAL):
        return to_wsl(PISHRINK_LOCAL)
    # modo exe (onefile): extraer la copia incluida con --add-data (sin internet)
    bundled = os.path.join(getattr(sys, "_MEIPASS", BASE_DIR), "pishrink.sh")
    if os.path.exists(bundled) and os.path.abspath(bundled) != os.path.abspath(PISHRINK_LOCAL):
        shutil.copyfile(bundled, PISHRINK_LOCAL)
        log("pishrink.sh extraido del ejecutable")
        return to_wsl(PISHRINK_LOCAL)
    log("descargando pishrink.sh...")
    wlp = to_wsl(PISHRINK_LOCAL)
    r = wsl_root(f"wget -q {PISHRINK_URL} -O {wlp} && chmod +x {wlp}")
    if r.returncode != 0 or not os.path.exists(PISHRINK_LOCAL):
        raise RuntimeError("no se pudo obtener pishrink.sh")
    log("pishrink.sh listo")
    return wlp


def run_pishrink(img_win, compress, log, on_output=None):
    """Ejecuta pishrink sobre el .img. Si el loop falla en /mnt/c, reintenta
    copiando a disco nativo de WSL (fallback automatico)."""
    wlp_script = ensure_pishrink(log)
    wimg = to_wsl(img_win)

    def attempt(path, tag):
        log(f"pishrink {tag}...")
        argv = ["wsl", "-u", "root", "--", "bash", wlp_script]
        if compress:
            argv.append("-Z")
        argv.append(path)
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        buf = []
        for raw in p.stdout:
            line = decode_wsl(raw).rstrip()
            if line:
                buf.append(line)
                if on_output:
                    on_output(line)
        p.wait()
        return p.returncode, "\n".join(buf)

    rc, out = attempt(wimg, "")
    if rc == 0:
        return True, out
    log("pishrink fallo en el primer intento — salida:")
    for ln in out.splitlines()[-12:]:
        log("  pishrink| " + ln)
    low = out.lower()
    # Deteccion PRECISA de problema de loop device (no valen palabras sueltas:
    # la salida normal contiene "/dev/loop0" sin ser un error).
    loop_fail = re.search(
        r"failed to set up loop|losetup:\s*\S*\s*(fail|error|no such)|"
        r"cannot (find|open|setup) loop|no loop device|"
        r"failed to setup loop device", low)
    if loop_fail:
        log("problema de loop device sobre /mnt/c — reintentando en disco nativo de WSL")
        stage = "/var/tmp/vigia_sdclone"
        cp = wsl_root(f"rm -rf {stage} && mkdir -p {stage} && cp {wimg} {stage}/img && chmod 644 {stage}/img",
                      timeout=3600)
        if cp.returncode != 0:
            return False, out + "\n" + (cp.stderr or cp.stdout)
        rc2, out2 = attempt(f"{stage}/img", "en WSL")
        if rc2 == 0:
            back = wsl_root(f"cp {stage}/img {wimg} && rm -rf {stage}", timeout=3600)
            if back.returncode != 0:
                return False, out2 + "\n(no se pudo devolver el img: " + (back.stderr or back.stdout) + ")"
            return True, out2
        return False, out2
    return False, out


def verify_image(img_win, log):
    """Verifica tamano y tipo de archivo via WSL `file`."""
    wimg = to_wsl(img_win)
    r = wsl_root(f'file "{wimg}" 2>/dev/null; stat -c "SIZE=%s" "{wimg}" 2>/dev/null')
    info = (r.stdout or "").strip()
    size = None
    m = re.search(r"SIZE=(\d+)", info)
    if m:
        size = int(m.group(1))
    kind = info.split("SIZE=")[0].strip()
    log("verificacion: " + (kind or "sin salida de file"))
    return size, kind


# ---------------------------------------------------------------- volcado nativo Win32

def raw_dump_win(disk_number, img_path, size_bytes, q, cancel):
    """Volcado crudo del disco desde Windows (API Win32, SIN wsl --mount).

    Motivo: este lector de tarjetas no es adjuntable al VM de WSL
    (error HCS/0x8007000f tras todos los intentos: letra, sin letra,
    disco online, wsl --shutdown). Windows lee \\PhysicalDriveN directo
    con CreateFile/ReadFile — lo mismo que hace Win32DiskImager/dd.
    Requiere permiso de Administrador (lo pide el programa al abrir).
    """
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    GENERIC_READ = 0x80000000
    FILE_SHARE_RW = 0x1 | 0x2          # permite leer aunque Windows tenga D:
    OPEN_EXISTING = 3
    INVALID_HANDLE = ctypes.c_void_p(-1).value

    path = f"\\\\.\\PhysicalDrive{disk_number}"
    h = k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_RW, None,
                        OPEN_EXISTING, 0, None)
    if h in (INVALID_HANDLE, None):
        raise RuntimeError(
            f"no se pudo abrir {path} para lectura "
            f"(WinError {k32.GetLastError()}) — ¿permisos de Administrador?")
    try:
        # reanudar: si ya hay un volcado previo corto, continuar desde su fin
        existing = os.path.getsize(img_path) if os.path.exists(img_path) else 0
        if existing > size_bytes:
            raise RuntimeError(
                f"el archivo existente ({existing}) es mas grande que el "
                f"disco ({size_bytes}) — borralo y vuelve a empezar")
        if existing:
            k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                             ctypes.c_void_p, wintypes.DWORD]
            k32.SetFilePointerEx.restype = wintypes.BOOL
            if not k32.SetFilePointerEx(h, existing, None, 0):   # FILE_BEGIN
                raise RuntimeError(f"seek a {existing} fallo "
                                   f"(WinError {k32.GetLastError()})")
        CHUNK = 4 * 1024 * 1024
        buf = ctypes.create_string_buffer(CHUNK)
        nread = wintypes.DWORD()
        offset = existing
        last_pct = offset * 100 // size_bytes if size_bytes else 0
        with open(img_path, "ab") as f:      # "ab" = siempre al final
            while offset < size_bytes:
                if cancel.is_set():
                    raise RuntimeError("cancelado por el usuario")
                want = min(CHUNK, size_bytes - offset)
                ok = k32.ReadFile(h, buf, want, ctypes.byref(nread), None)
                if not ok or nread.value == 0:
                    raise RuntimeError(
                        f"lectura fallida en offset {offset} "
                        f"(WinError {k32.GetLastError()}) — el archivo se "
                        f"reanudara solo en la proxima ejecucion")
                f.write(buf.raw[:nread.value])
                offset += nread.value
                pct = offset * 100 // size_bytes
                if pct != last_pct:
                    last_pct = pct
                    q.put(("progress", int(pct)))
            f.flush()
            os.fsync(f.fileno())             # fuerza el disco antes de validar
        # validacion POR TAMAÑO REAL en disco (no el contador interno)
        actual = os.path.getsize(img_path)
        if actual != size_bytes:
            raise RuntimeError(
                f"volcado incompleto: archivo {actual} de {size_bytes} bytes "
                f"(faltan {size_bytes - actual}) — vuelve a ejecutar y se "
                f"reanudara automatico")
        return actual
    finally:
        k32.CloseHandle(h)


def restore_letter(disk_number):
    """Best-effort: devolver letra a la particion FAT32 tras el volcado
    (nuestros intentos de montaje pueden haberla quitado)."""
    try:
        ps(f"Get-Partition -DiskNumber {disk_number} -PartitionNumber1 | "
           f"Add-PartitionAccessPath -AssignDriveLetter")
    except Exception:
        pass


# ---------------------------------------------------------------- volcado (hilo)

def worker_clone(cfg, q: "queue.Queue", resp: "queue.Queue",
                 cancel: threading.Event):
    """q = eventos (worker -> GUI) · resp = respuestas (GUI -> worker).

    IMPORTANTE: DOS colas distintas; con una sola el worker se responderia a
    si mismo (pop de su propio ask) y los dialogos nunca esperarian.
    """
    """Ejecuta todo el pipeline; reporta eventos por la cola q."""
    def log(msg):
        q.put(("log", msg))

    try:
        disk = cfg["disk"]
        img = cfg["image"]
        compress = cfg["compress"]

        total = int(disk["Size"])
        folder = os.path.dirname(img)
        skip_dump = False

        # --- archivo existente: reanudar / reutilizar / empezar de cero ---
        if os.path.exists(img):
            ex = os.path.getsize(img)
            if 0 < ex < total:
                q.put(("ask", (
                    f"Ya existe un volcado INCOMPLETO:\n{img}\n\n"
                    f"Actual: {ex/1024**3:.2f} GB de {total/1024**3:.2f} GB "
                    f"(faltan {(total-ex)/1024**2:.0f} MB).\n\n"
                    "¿Continuar desde donde quedó?\n"
                    "Sí = reanudar (rápido) · No = empezar de cero")))
                if resp.get() != "yes":
                    os.remove(img)
                    log("volcado incompleto descartado — se empezara de cero")
            elif ex == total:
                q.put(("ask", (
                    f"Ya existe un volcado COMPLETO y verificado:\n{img}\n\n"
                    f"({ex/1024**3:.2f} GB).\n\n"
                    "¿Usarlo directo (saltar al pishrink)?\n"
                    "Sí = continuar desde ahí · No = repetir desde cero")))
                if resp.get() == "yes":
                    skip_dump = True
                    log("volcado existente completo — se omite el volcado")
                else:
                    os.remove(img)
                    log("volcado descartado — se empezara de cero")
            elif ex > total:
                os.remove(img)
                log("archivo existente mas grande que el disco — descartado")

        existing = os.path.getsize(img) if os.path.exists(img) else 0
        needed = 0 if skip_dump else (total - existing)
        free = shutil.disk_usage(folder).free
        if free < needed:
            raise RuntimeError(
                f"espacio insuficiente: se necesitan {needed/(1024**3):.1f} GB y hay "
                f"{free/(1024**3):.1f} GB libres en {folder}")

        log("verificando dependencias de WSL (para pishrink)...")
        if not wsl_ensure_deps(log):
            raise RuntimeError("faltan dependencias en WSL")

        if skip_dump:
            q.put(("progress", 100))
            log("volcado completo (reutilizado)")
        else:
            # --- volcado crudo NATIVO de Windows (sin wsl --mount: este lector
            # de tarjetas no es adjuntable al VM de WSL, error HCS/0x8007000f) ---
            if cancel.is_set():
                raise RuntimeError("cancelado")
            log(f"volcado crudo {total/(1024**3):.1f} GB desde Windows"
                + (f" (reanudando desde {existing/1024**3:.2f} GB)" if existing else "")
                + " — esto tarda...")
            bytes_ok = raw_dump_win(disk["Number"], img, total, q, cancel)
            q.put(("progress", 100))
            log(f"volcado: {bytes_ok} de {total} bytes verificados en disco")
            restore_letter(disk["Number"])   # devolver la letra D: si se habia quitado

        actual = os.path.getsize(img)
        log(f"archivo crudo: {actual/(1024**3):.2f} GB")

        # --- pishrink ---
        def shrink_out(line):
            if len(line) <= 120:
                log("  pishrink| " + line)
        ok, out = run_pishrink(img, compress, log, on_output=shrink_out)
        if not ok:
            raise RuntimeError("pishrink fallo:\n" + out[-1500:])

        # --- verificacion ---
        fsize, kind = verify_image(img, log)
        final = os.path.getsize(img)
        q.put(("progress", 100))
        msg = (f"Imagen lista:\n{img}\n"
               f"Tamaño: {final/(1024**3):.2f} GB"
               + (f" (comprimida, era {actual/(1024**3):.2f} GB)" if compress else
                  f" (volcado crudo {actual/(1024**3):.2f} GB)"))
        log(msg.replace("\n", " | "))
        q.put(("done", True, msg))
    except Exception as e:
        try:
            wsl_unmount()
        except Exception:
            pass
        try:
            restore_letter(cfg["disk"]["Number"])   # devolver D: si se quito
        except Exception:
            pass
        q.put(("done", False, str(e)))
    finally:
        state_clear()


# ---------------------------------------------------------------- interfaz

class App(tk.Tk):
    def __init__(self, selftest=False):
        super().__init__()
        self.title(f"VigIA · Imagen de SD de la Raspberry Pi  (v{VERSION})")
        self.geometry("760x640")
        self.resizable(False, False)
        self.q = queue.Queue()
        self.resp = queue.Queue()   # respuestas GUI -> worker (colas separadas)
        self.cancel = threading.Event()
        self.worker = None
        self.disks = []
        self.selftest = selftest
        self._build()
        self._refresh_preflight()
        self.after(150, self._poll)

    # ---------- UI ----------
    def _build(self):
        pad = {"padx": 10, "pady": 5}
        frm = ttk.Frame(self)
        frm.pack(fill="both", expand=True)

        # Preflight
        box = ttk.LabelFrame(frm, text="1 · Estado del sistema (preflight)")
        box.pack(fill="x", **pad)
        self.lbl_wsl = ttk.Label(box, text="WSL2: verificando...", anchor="w")
        self.lbl_wsl.pack(fill="x", padx=8, pady=2)
        self.lbl_virt = ttk.Label(box, text="Virtualización: verificando...", anchor="w")
        self.lbl_virt.pack(fill="x", padx=8, pady=2)
        self.lbl_reboot = ttk.Label(box, text="", anchor="w")
        self.lbl_reboot.pack(fill="x", padx=8, pady=2)
        rowb = ttk.Frame(box)
        rowb.pack(fill="x", padx=8, pady=4)
        self.btn_wsl = ttk.Button(rowb, text="Activar WSL2", command=self._on_activate_wsl)
        self.btn_wsl.pack(side="left")
        self.btn_distro = ttk.Button(rowb, text="Instalar Ubuntu (WSL)", command=self._on_install_distro)
        self.btn_distro.pack(side="left", padx=6)
        self.btn_reboot = ttk.Button(rowb, text="Reiniciar PC", command=self._on_reboot)
        self.btn_reboot.pack(side="left", padx=6)
        ttk.Button(rowb, text="Re-verificar", command=self._refresh_preflight).pack(side="right")

        # SD
        box2 = ttk.LabelFrame(frm, text="2 · SD de la Raspberry Pi  (¿dónde está?)")
        box2.pack(fill="x", **pad)
        r2 = ttk.Frame(box2)
        r2.pack(fill="x", padx=8, pady=4)
        ttk.Label(r2, text="Disco:").pack(side="left")
        self.cmb_disk = ttk.Combobox(r2, state="readonly", width=64)
        self.cmb_disk.pack(side="left", padx=6, fill="x", expand=True)
        ttk.Button(r2, text="Detectar", command=self._refresh_disks).pack(side="left")
        self.lbl_diskinfo = ttk.Label(box2, text="(sin detectar — conecta la SD y pulsa Detectar)",
                                      anchor="w", foreground="#666")
        self.lbl_diskinfo.pack(fill="x", padx=8, pady=(0, 6))

        # Destino
        box3 = ttk.LabelFrame(frm, text="3 · ¿Dónde se guarda la imagen?")
        box3.pack(fill="x", **pad)
        r3 = ttk.Frame(box3)
        r3.pack(fill="x", padx=8, pady=4)
        ttk.Label(r3, text="Carpeta:").pack(side="left")
        default = os.path.join(os.path.expanduser("~"), "Documents", "VigIA", "backups", "nodo")
        self.var_folder = tk.StringVar(value=default)
        ttk.Entry(r3, textvariable=self.var_folder, width=56).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(r3, text="Examinar...", command=self._pick_folder).pack(side="left")
        r4 = ttk.Frame(box3)
        r4.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(r4, text="Nombre:").pack(side="left")
        hoy = datetime.datetime.now().strftime("%d%m%y")
        self.var_name = tk.StringVar(value=f"DeviceInfeVision_Backup{hoy}.img")
        ttk.Entry(r4, textvariable=self.var_name, width=34).pack(side="left", padx=4)
        self.var_z = tk.BooleanVar(value=False)
        ttk.Checkbutton(r4, text="Comprimir a .img.xz (pishrink -Z)",
                        variable=self.var_z).pack(side="left", padx=12)

        # Accion
        box4 = ttk.Frame(frm)
        box4.pack(fill="x", **pad)
        self.btn_start = ttk.Button(box4, text="▶  EMPEZAR", command=self._on_start)
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(box4, text="Cancelar", command=self._on_cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=8)
        self.lbl_state = ttk.Label(box4, text="Listo cuando el sistema este en verde.", anchor="w")
        self.lbl_state.pack(side="left", padx=10)

        self.pbar = ttk.Progressbar(frm, maximum=100)
        self.pbar.pack(fill="x", padx=10, pady=(0, 4))

        # Log
        box5 = ttk.LabelFrame(frm, text="Registro")
        box5.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.txt = tk.Text(box5, height=10, state="disabled", font=("Consolas", 9))
        self.txt.pack(side="left", fill="both", expand=True)
        scr = ttk.Scrollbar(box5, command=self.txt.yview)
        scr.pack(side="right", fill="y")
        self.txt.configure(yscrollcommand=scr.set)

    def log(self, msg):
        self.txt.configure(state="normal")
        self.txt.insert("end", msg + "\n")
        self.see_end = True
        self.txt.configure(state="disabled")
        self.txt.yview_moveto(1.0)

    # ---------- preflight ----------
    def _refresh_preflight(self):
        st, det = wsl_status()
        state = state_load()
        colors = {"ready": "#0a8f3c", "not_installed": "#c0392b", "v1": "#c0392b",
                  "no_distro": "#d68910", "unknown": "#888"}
        textos = {
            "ready": f"✅ WSL2 listo — {det}",
            "not_installed": "❌ WSL2 no está instalado",
            "v1": "⚠️ WSL en versión 1 — se necesita la 2",
            "no_distro": "⚠️ Falta una distribución Linux (Ubuntu)",
            "unknown": f"❓ {det}",
        }
        self.lbl_wsl.configure(text=textos.get(st, det), foreground=colors.get(st, "#888"))
        self.wsl_state = st
        ok, vdet = virtualization_ok()
        self.lbl_virt.configure(
            text=("✅ " if ok else "⚠️ ") + vdet,
            foreground="#0a8f3c" if ok else "#d68910")
        if reboot_pending() or state.get("stage") == "reboot_pending":
            self.lbl_reboot.configure(
                text="🔁 Hay un reinicio pendiente — reinicia y vuelve a abrir el programa (se reanuda solo)."
                     if state.get("stage") == "reboot_pending" else
                     "🔁 Windows tiene un reinicio pendiente.",
                foreground="#d68910")
        else:
            self.lbl_reboot.configure(text="")
            if state.get("stage") == "reboot_pending":
                state_clear()
        self.btn_wsl.configure(state="normal" if st in ("not_installed", "v1") else "disabled")
        self.btn_distro.configure(state="normal" if st == "no_distro" else "disabled")
        self.btn_reboot.configure(
            state="normal" if (reboot_pending() or state.get("stage") == "reboot_pending") else "disabled")
        self._update_start_state()

    def _on_activate_wsl(self):
        if not messagebox.askyesno(
                "Activar WSL2",
                "Se instalará WSL2 (componentes de Windows).\n"
                "Se pedirá permiso de Administrador (UAC) y probablemente habrá que REINICIAR.\n\n"
                "¿Continuar?"):
            return
        state_save({"stage": "reboot_pending"})
        activate_wsl()
        self.log("Solicitud de activación WSL2 enviada. Reinicia cuando Windows lo pida.")
        self._refresh_preflight()

    def _on_install_distro(self):
        install_distro_interactive()
        self.log("Consola de instalación de Ubuntu abierta — completa el usuario/contraseña allí.")

    def _on_reboot(self):
        subprocess.run(["shutdown", "/r", "/t", "15", "/c",
                        "VigIA SD clone: reinicio para activar WSL2"], check=False)

    # ---------- discos ----------
    def _refresh_disks(self):
        raw = list_disks()
        self.disks = [disk_fingerprint(d) for d in raw]
        opciones = []
        for d in self.disks:
            tag = " ⚠️SISTEMA" if d.get("IsSystem") else ""
            flags = (" [" + ", ".join(d["_flags"]) + "]") if d["_flags"] else ""
            letras = "/".join(d.get("_letters") or []) or "sin letra"
            opciones.append(
                f"Disco {d['Number']} → {letras}: {d.get('Model','?')[:34]} · {d['_gb']:.0f} GB "
                f"· {d.get('Bus','?')}{flags}{tag}")
        self.cmb_disk["values"] = opciones
        if opciones:
            # preseleccionar el primero que no sea del sistema
            for i, d in enumerate(self.disks):
                if not d.get("IsSystem"):
                    self.cmb_disk.current(i)
                    break
            self.log(f"detectados {len(self.disks)} disco(s)")
        else:
            self.log("no se detectaron discos (¿conectaste la SD?)")
        self._on_disk_sel()

    def _selected_disk(self):
        i = self.cmb_disk.current()
        if i is None or i < 0 or i >= len(self.disks):
            return None
        return self.disks[i]

    def _on_disk_sel(self, *_):
        d = self._selected_disk()
        if not d:
            self.lbl_diskinfo.configure(text="(selecciona un disco)")
            self._update_start_state()
            return
        if d.get("IsSystem"):
            self.lbl_diskinfo.configure(
                text="⛔ Este es el disco de Windows — NO se puede elegir (protegido).",
                foreground="#c0392b")
        else:
            parts = d["_parts"]
            pdet = ", ".join(f"{p['Size']//(1024**2)} MB" for p in parts)
            letras = "/".join(d.get("_letters") or []) or "sin letra"
            self.lbl_diskinfo.configure(
                text=(f"Disco {d['Number']} · letra {letras} · {d.get('Model','?')} · {d['_gb']:.1f} GB · "
                      f"particiones: [{pdet}] · " +
                      ("⚠️ posibles senales de SD de Pi" if d["_flags"] else "revisa que sea la SD")),
                foreground="#333")
        self._update_start_state()

    # ---------- destino ----------
    def _pick_folder(self):
        folder = filedialog.askdirectory(initialdir=self.var_folder.get() or "~")
        if folder:
            self.var_folder.set(folder)

    # ---------- arranque ----------
    def _update_start_state(self):
        if self.worker and self.worker.is_alive():
            return
        ok = (getattr(self, "wsl_state", "") == "ready" and
              self._selected_disk() is not None and
              not self._selected_disk().get("IsSystem") and
              bool(self.var_folder.get().strip()) and
              bool(self.var_name.get().strip()))
        self.btn_start.configure(state="normal" if ok else "disabled")
        if not ok and getattr(self, "wsl_state", "") != "ready":
            self.lbl_state.configure(text="Falta WSL2 — actívalo arriba.")
        elif not ok and self._selected_disk() is None:
            self.lbl_state.configure(text="Elige la SD (pulsa Detectar).")
        else:
            self.lbl_state.configure(text="Listo para empezar.")

    def _on_start(self):
        d = self._selected_disk()
        if not d or d.get("IsSystem"):
            messagebox.showerror("Disco no válido", "Elige la SD (no el disco de Windows).")
            return
        folder = self.var_folder.get().strip()
        name = self.var_name.get().strip()
        if not name.lower().endswith(".img"):
            name += ".img"
        img = os.path.join(folder, name)
        gb = d["_gb"]
        parts = d["_parts"]
        letras = "/".join(d.get("_letters") or []) or "sin letra"
        pdet = "\n".join(f"   partición: {p['Size']//(1024**2)} MB" for p in parts)
        msg = (f"Vas a volcar a imagen:\n\n"
               f"  SD: Disco {d['Number']} · letra {letras} · {d.get('Model','?')} · {gb:.1f} GB\n{pdet}\n\n"
               f"  → {img}\n\n"
               f"⚠️ ¿La Raspberry Pi ya está APAGADA y la SD sacada de ella?\n"
               f"⚠️ Se requiere permiso de Administrador.")
        if not messagebox.askyesno("Confirmar operación", msg):
            return
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as e:
            messagebox.showerror("Carpeta", f"No se pudo crear:\n{e}")
            return

        cfg = {"disk": d, "image": img, "compress": bool(self.var_z.get())}
        self.cancel.clear()
        self.worker = threading.Thread(target=worker_clone,
                                       args=(cfg, self.q, self.resp, self.cancel),
                                       daemon=True)
        self.worker.start()
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.pbar.configure(mode="determinate", value=0)
        self.lbl_state.configure(text="Trabajando…")
        self.log(f"inicio: disco {d['Number']} -> {img}")

    def _on_cancel(self):
        self.cancel.set()
        self.log("cancel solicitado…")

    # ---------- cola ----------
    def _poll(self):
        try:
            while True:
                kind = self.q.get_nowait()
                if kind[0] == "log":
                    self.log(kind[1])
                elif kind[0] == "progress":
                    self.pbar.configure(value=kind[1])
                    self.lbl_state.configure(text=f"Volcado… {kind[1]}%")
                elif kind[0] == "ask":
                    yes = messagebox.askyesno("Archivo existente", kind[1])
                    self.resp.put("yes" if yes else "no")
                elif kind[0] == "ask_overwrite":
                    yes = messagebox.askyesno(
                        "Archivo existente", f"Ya existe:\n{kind[1]}\n\n¿Sobrescribir?")
                    self.resp.put("yes" if yes else "no")
                elif kind[0] == "done":
                    ok, msg = kind[1], kind[2]
                    self.btn_cancel.configure(state="disabled")
                    self.btn_start.configure(state="normal")
                    self._refresh_preflight()
                    if ok:
                        self.pbar.configure(value=100)
                        self.lbl_state.configure(text="✅ Imagen creada")
                        self.log("LISTO: " + msg.replace("\n", " "))
                        if messagebox.askyesno("Completado", msg + "\n\n¿Abrir la carpeta?"):
                            folder = os.path.dirname(self.var_folder.get() + "/" + self.var_name.get())
                            os.startfile(os.path.dirname(os.path.join(
                                self.var_folder.get(), self.var_name.get())))
                    else:
                        self.lbl_state.configure(text="❌ Error — ver registro")
                        self.log("ERROR: " + msg)
                        messagebox.showerror("Error", msg)
        except queue.Empty:
            pass
        self.after(150, self._poll)


# ---------------------------------------------------------------- selftest

def selftest(with_shrink=False):
    print(f"=== selftest {APP_NAME} v{VERSION} ===")
    print(f"admin: {is_admin()} · python: {sys.version.split()[0]}")
    st, det = wsl_status()
    print(f"wsl: {st} — {det}")
    ok, vdet = virtualization_ok()
    print(f"virtualizacion: {ok} — {vdet}")
    print(f"reinicio pendiente: {reboot_pending()}")
    disks = [disk_fingerprint(d) for d in list_disks()]
    print(f"discos: {len(disks)}")
    for d in disks:
        letras = "/".join(d.get("_letters") or []) or "sin letra"
        print(f"  #{d['Number']} [{letras}] {d.get('Model','?')} {d['_gb']:.1f} GB bus={d.get('Bus')} "
              f"sistema={d.get('IsSystem')} flags={d['_flags']} parts={len(d['_parts'])}")
    if st == "ready":
        print("deps WSL:", "ok" if wsl_ensure_deps(lambda m: print("  ", m)) else "FALLA")
        if with_shrink:
            # prueba de pipeline: dummy REALISTA (MBR + FAT32 + ext4, como una SD
            # de Pi) construido en disco NATIVO de WSL (losetup -P no funciona
            # sobre archivos drvfs) y pishrink sobre /mnt/c (losetup -o simple
            # si funciona ahi — asi se valida el pipeline real del programa).
            folder = os.path.join(BASE_DIR, "selftest_tmp")
            os.makedirs(folder, exist_ok=True)
            dummy = os.path.join(folder, "dummy_pi.img")
            native = "/var/tmp/vigia_dummy.img"
            print("creando dummy realista (192 MB, MBR + FAT32 + ext4) en disco nativo WSL...")
            build = (
                "umount /mnt/p2 2>/dev/null; rmdir /mnt/p2 2>/dev/null; "
                "losetup -D 2>/dev/null; "
                f"rm -f '{native}'; "
                f"dd if=/dev/zero of='{native}' bs=1M count=192 status=none && "
                f"parted -s '{native}' mklabel msdos && "
                f"parted -s '{native}' mkpart primary fat32 1MiB 65MiB && "
                f"parted -s '{native}' mkpart primary ext4 65MiB 100% && "
                f"parted -s '{native}' set 1 boot on && "
                f"L=$(losetup -fP --show '{native}') && "
                f"mkfs.vfat \"${{L}}p1\" >/dev/null 2>&1; "
                f"mkfs.ext4 -q -F \"${{L}}p2\" && "
                f"mkdir -p /mnt/p2 && mount \"${{L}}p2\" /mnt/p2 && "
                f"dd if=/dev/zero of=/mnt/p2/datos.bin bs=1M count=40 status=none; "
                f"umount /mnt/p2 2>/dev/null; losetup -d \"$L\" 2>/dev/null; "
                # verificacion real: tunear el ext4 por offset (lo que hara pishrink)
                f"PS=$(parted -ms '{native}' unit B print | tail -n 1 | cut -d: -f2 | tr -d B); "
                f"L2=$(losetup -f --show -o \"$PS\" '{native}') && "
                f"tune2fs -l \"$L2\" >/dev/null 2>&1; TRC=$?; losetup -d \"$L2\" 2>/dev/null; "
                f"if [ $TRC -eq 0 ]; then cp '{native}' '{to_wsl(dummy)}' && echo DUMMY_OK; "
                f"else echo DUMMY_BAD_MAGIC; fi")
            r = wsl_root(build, timeout=300)
            if os.environ.get("VIGIA_DEBUG_BUILD"):
                print("BUILD-COMMAND:\n" + build)
            if "DUMMY_OK" not in (r.stdout or ""):
                print("  FALLO creando dummy:", (r.stderr or r.stdout)[-500:])
            else:
                print("dummy copiado a /mnt/c, ejecutando pishrink ahi...")
                ok2, out = run_pishrink(dummy, False, lambda m: print("  ", m))
                print("  pishrink:", "OK" if ok2 else "FALLA")
                if not ok2:
                    print(out[-800:])
                size, kind = verify_image(dummy, lambda m: print("  ", m))
                print(f"  verificacion: size={size} kind={kind}")
                if ok2 and size and size < 192 * 1024 * 1024:
                    print("  SHRINK VALIDADO: la imagen se encogio")
                try:
                    os.remove(dummy)
                except Exception:
                    pass
                wsl_root(f"rm -f '{native}'")
            wsl_unmount()
    print("=== fin selftest ===")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Imagen replicable de la SD de la Raspberry Pi (volcado + pishrink)")
    ap.add_argument("--selftest", action="store_true", help="diagnostico sin GUI")
    ap.add_argument("--selftest-shrink", action="store_true", help="selftest + prueba de pishrink")
    args = ap.parse_args()

    if args.selftest or args.selftest_shrink:
        selftest(with_shrink=args.selftest_shrink)
        return

    if os.name != "nt":
        print("Este programa esta pensado para Windows (usa WSL2). En Linux/Mac usaria las herramientas nativas.")
    if not is_admin():
        if messagebox.askyesno(
                "Administrador requerido",
                "Para montar la SD y activar WSL2 hace falta permiso de Administrador.\n"
                "Se volvera a abrir con elevación (UAC). ¿Continuar?"):
            if elevate_and_relaunch():
                return
            messagebox.showerror("Error", "No se pudo elevar el programa.")
            return
        return

    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
