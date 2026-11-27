from __future__ import annotations

import importlib.util
import os
import platform
import re
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from typing import Dict

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _read_version(executable_path: str) -> str:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    result = subprocess.run(
        [executable_path, "--version"],
        check=True,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=15,
        creationflags=creationflags,
    )
    output = f"{result.stdout}\n{result.stderr}".strip()
    match = re.search(r"\b(\d+\.\d+\.\d+\.\d+)\b", output)
    if not match:
        raise RuntimeError(output or "el ejecutable no devolvió una versión")
    return match.group(1)


def main() -> int:
    load_dotenv(ROOT / ".env", override=False)

    checks: Dict[str, bool] = {
        "Python >= 3.10": sys.version_info >= (3, 10),
    }

    for module in (
        "selenium",
        "dotenv",
        "filelock",
        "holidays",
        "openpyxl",
        "xlrd",
        "tzdata",
    ):
        checks[f"paquete {module}"] = _module_available(module)

    if platform.system() == "Windows":
        for module in ("pywinauto", "pyautogui", "cv2", "numpy"):
            checks[f"paquete {module} (RDP)"] = _module_available(module)

    env_file = ROOT / ".env"
    checks[".env existe"] = env_file.is_file()

    chromium = os.path.expandvars(os.getenv("CHROMIUM_PATH", "").strip())
    driver = os.path.expandvars(os.getenv("WEBDRIVER_CHROME_DRIVER", "").strip())

    checks["CHROMIUM_PATH configurado"] = bool(chromium)
    checks["Chrome for Testing encontrado"] = bool(chromium) and Path(chromium).is_file()
    checks["WEBDRIVER_CHROME_DRIVER configurado"] = bool(driver)
    checks["ChromeDriver encontrado"] = bool(driver) and Path(driver).is_file()

    browser_version = None
    driver_version = None
    version_error = None

    if checks["Chrome for Testing encontrado"]:
        try:
            browser_version = _read_version(chromium)
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            version_error = f"Chrome for Testing: {exc}"

    if checks["ChromeDriver encontrado"]:
        try:
            driver_version = _read_version(driver)
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            detail = f"ChromeDriver: {exc}"
            version_error = f"{version_error}; {detail}" if version_error else detail

    versions_match = (
        browser_version is not None
        and driver_version is not None
        and browser_version == driver_version
    )
    checks["Versiones Chrome for Testing y ChromeDriver idénticas"] = versions_match

    assets = ROOT / "assets" / "rdp"
    checks["Plantilla CARGA DATA"] = (assets / "carga_data.png").is_file()
    checks["Plantilla de diálogo de cierre DTW"] = (assets / "sap_dtw_crash_dialog.png").is_file()
    checks["BAT CARGA DATA con verificación MDB"] = (assets / "CARGA_DATA_visual.bat").is_file()
    checks["Exportador VBScript OLOG/LOG1"] = (assets / "export_dtw_run.vbs").is_file()
    checks["Verificador DTW MDB"] = (ROOT / "src" / "sap_dtw_database_verifier.py").is_file()

    dtw_exe = os.getenv("DTW_EXE_PATH", r"C:\Program Files\SAP\Data Transfer Workbench\DTW.exe").strip()
    dtw_xml = os.getenv("DTW_XML_PATH", r"C:\Users\dsepulveda\3.xml").strip()
    dtw_mdb = os.getenv(
        "DTW_MDB_PATH",
        r"C:\ProgramData\SAP\SAP Business One\Log\Data Transfer Workbench\manager\dtw.mdb",
    ).strip()
    dtw_company = os.getenv("DTW_COMPANY_DB", "ZKMEID_ONFIELD_E4").strip()
    dtw_user = os.getenv("DTW_SAP_USER", "manager").strip()
    dtw_exe_path = PureWindowsPath(dtw_exe)
    dtw_xml_path = PureWindowsPath(dtw_xml)
    dtw_mdb_path = PureWindowsPath(dtw_mdb)
    checks["DTW_EXE_PATH absoluto y termina en DTW.exe"] = (
        bool(dtw_exe) and dtw_exe_path.is_absolute() and dtw_exe_path.suffix.lower() == ".exe"
    )
    checks["DTW_XML_PATH ruta absoluta"] = bool(dtw_xml) and dtw_xml_path.is_absolute()
    checks["DTW_MDB_PATH absoluto y termina en dtw.mdb"] = (
        bool(dtw_mdb) and dtw_mdb_path.is_absolute() and dtw_mdb_path.name.lower() == "dtw.mdb"
    )
    checks["DTW_COMPANY_DB configurado"] = bool(dtw_company)
    checks["DTW_SERVER configurado"] = bool(os.getenv("DTW_SERVER", "NDB@hanab1:30013").strip())
    checks["DTW_SAP_USER configurado"] = bool(dtw_user)

    if platform.system() == "Windows":
        onedrive_dir = os.path.expandvars(
            os.getenv("ONEDRIVE_LOCAL_SYNC_DIR", "").strip()
        )
        remote_csv = os.getenv("RDP_REMOTE_CSV_PATH", "").strip()
        remote_path = PureWindowsPath(remote_csv)
        checks["ONEDRIVE_LOCAL_SYNC_DIR configurado"] = bool(onedrive_dir)
        checks["Carpeta OneDrive local existente"] = (
            bool(onedrive_dir) and Path(onedrive_dir).is_dir()
        )
        checks["RDP_REMOTE_CSV_PATH configurado"] = bool(remote_csv)
        checks["RDP_REMOTE_CSV_PATH válido"] = (
            bool(remote_csv)
            and remote_path.is_absolute()
            and remote_path.name.lower() == "cartola.csv"
        )

    ok = True
    for label, passed in checks.items():
        print(f"[{'OK' if passed else 'FAIL'}] {label}")
        if not passed:
            ok = False

    if browser_version:
        print(f"INFO: versión de Chrome for Testing: {browser_version}")
    if driver_version:
        print(f"INFO: versión de ChromeDriver: {driver_version}")
    if version_error:
        print(f"ERROR: no se pudo consultar la versión: {version_error}")

    if not checks[".env existe"]:
        print("INFO: copia .env.example a .env y define las variables necesarias.")
    if not checks["CHROMIUM_PATH configurado"]:
        print("INFO: indica la ruta absoluta de chrome.exe de Chrome for Testing en CHROMIUM_PATH.")
    elif not checks["Chrome for Testing encontrado"]:
        print("INFO: revisa CHROMIUM_PATH; el archivo indicado no existe.")
    if not checks["WEBDRIVER_CHROME_DRIVER configurado"]:
        print("INFO: indica la ruta absoluta de chromedriver.exe en WEBDRIVER_CHROME_DRIVER.")
    elif not checks["ChromeDriver encontrado"]:
        print("INFO: revisa WEBDRIVER_CHROME_DRIVER; el archivo indicado no existe.")
    if (
        browser_version is not None
        and driver_version is not None
        and browser_version != driver_version
    ):
        print(
            "INFO: descarga Chrome for Testing y ChromeDriver con exactamente "
            "la misma versión."
        )
    if platform.system() == "Windows":
        if not checks.get("ONEDRIVE_LOCAL_SYNC_DIR configurado", True):
            print("INFO: define ONEDRIVE_LOCAL_SYNC_DIR con la carpeta compartida de OneDrive sincronizada en este equipo.")
        if not checks.get("Carpeta OneDrive local existente", True):
            print("INFO: comprueba que OneDrive haya sincronizado la carpeta compartida y que la ruta local sea correcta.")
        if not checks.get("RDP_REMOTE_CSV_PATH configurado", True):
            print("INFO: define la ruta absoluta de cartola.csv en la carpeta OneDrive del equipo SAP.")
        if not checks.get("RDP_REMOTE_CSV_PATH válido", True):
            print("INFO: RDP_REMOTE_CSV_PATH debe ser una ruta absoluta de Windows terminada en cartola.csv.")
    if not checks["DTW_EXE_PATH absoluto y termina en DTW.exe"]:
        print("INFO: DTW_EXE_PATH debe apuntar al ejecutable DTW.exe del equipo SAP remoto.")
    if not checks["DTW_XML_PATH ruta absoluta"]:
        print("INFO: DTW_XML_PATH debe apuntar al archivo 3.xml del equipo SAP remoto.")
    if not checks["DTW_MDB_PATH absoluto y termina en dtw.mdb"]:
        print("INFO: DTW_MDB_PATH debe apuntar al dtw.mdb del usuario Windows que ejecuta DTW.")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
