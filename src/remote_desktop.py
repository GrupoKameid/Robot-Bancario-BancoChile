   
                                                                             
                                          
   

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import time
import uuid
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, Optional, Tuple

from .config import Config
from .logger import Logger
from .sap_dtw_database_verifier import SapDtwDatabaseVerifier, SapDtwDatabaseVerificationError

class RemoteDesktopError(RuntimeError):
    pass

class RemoteDesktop:
    _DIALOGS: Dict[str, str] = {
        "Conexión a Escritorio remoto": "Sí",
        "Advertencia de seguridad de conexión a Escritorio remoto": "Conectar",
    }

    def __init__(self, config: Config, logger: Logger) -> None:
        self.config = config
        self.logger = logger
        self.last_import_details: Dict[str, object] = {}
        self._sap_dtw_database_verifier = None

    def connect(self) -> None:
        if not self.config.get("rdp_enabled"):
            raise RemoteDesktopError(
                "RDP_ENABLED=false: el flujo exige conectar al escritorio remoto "
                "y ejecutar CARGA DATA. Activa RDP_ENABLED=true en .env."
            )

        if platform.system() != "Windows":
            raise RemoteDesktopError(
                "La conexión RDP y el clic en CARGA DATA requieren Windows "
                f"(mstsc.exe); sistema actual: {platform.system()}."
            )

        host = self.config.get("rdp_host")

        if not host:
            raise RemoteDesktopError(
                "Falta RDP_HOST para conectar al escritorio remoto."
            )

        user = str(self.config.get("rdp_user") or "")
        password = str(self.config.get("rdp_password") or "")
        domain = str(self.config.get("rdp_domain") or "") or None

        if user and password:
            self._save_credentials(
                host,
                user,
                password,
                domain,
            )

        rdp_file = self._write_rdp_file(
            host,
            user,
            domain,
        )

        self.logger.info(
            f"Abriendo conexión RDP a {host}..."
        )

        try:
            launch_cmd = [
                "mstsc.exe",
                str(rdp_file),
            ]

            self.logger.info(
                f"Comando RDP: {launch_cmd}"
            )

            subprocess.Popen(
                launch_cmd
            )

        except OSError as exc:
            raise RemoteDesktopError(
                f"No se pudo iniciar mstsc.exe: {exc}"
            ) from exc

        self._dismiss_connection_dialogs()

        self._wait_for_rdp_session(
            timeout=90.0
        )

        self._ensure_dpi_awareness()

        if bool(
            self.config.get("rdp_fullscreen")
        ):
            self._activate_fullscreen_after_connect()

        desktop_wait = float(
            self.config.get(
                "rdp_desktop_ready_seconds"
            )
            or 8
        )

        self.logger.info(
            f"Sesión RDP conectada; esperando {desktop_wait:.0f}s "
            "para que termine de cargar el escritorio."
        )

        time.sleep(
            desktop_wait
        )

        self.logger.info("Sesión RDP preparada para procesar cartolas SAP.")

    def validate_automation_configuration(self) -> None:
        if not bool(self.config.get("rdp_enabled")):
            raise RemoteDesktopError("RDP_ENABLED debe estar en true para procesar cartolas en SAP.")
        if platform.system() != "Windows":
            raise RemoteDesktopError("La automatización RDP de SAP requiere Windows en el equipo ejecutor.")
        if not str(self.config.get("rdp_host") or "").strip():
            raise RemoteDesktopError("Falta RDP_HOST en .env.")

        for key, label in (
            ("dtw_exe_path", "DTW_EXE_PATH"),
            ("dtw_xml_path", "DTW_XML_PATH"),
            ("dtw_mdb_path", "DTW_MDB_PATH"),
        ):
            value = str(self.config.get(key) or "").strip().strip('"')
            if not value or not PureWindowsPath(value).is_absolute():
                raise RemoteDesktopError(
                    f"{label} debe ser una ruta absoluta de Windows del equipo SAP remoto."
                )
        if PureWindowsPath(str(self.config.get("dtw_exe_path"))).suffix.lower() != ".exe":
            raise RemoteDesktopError("DTW_EXE_PATH debe terminar en DTW.exe.")
        if PureWindowsPath(str(self.config.get("dtw_mdb_path"))).name.lower() != "dtw.mdb":
            raise RemoteDesktopError("DTW_MDB_PATH debe apuntar al archivo dtw.mdb del usuario SAP.")
        if not str(self.config.get("dtw_company_db") or "").strip():
            raise RemoteDesktopError("Falta DTW_COMPANY_DB en .env.")
        if not str(self.config.get("dtw_server") or "").strip():
            raise RemoteDesktopError("Falta DTW_SERVER en .env.")
        if not str(self.config.get("dtw_sap_user") or "").strip():
            raise RemoteDesktopError("Falta DTW_SAP_USER en .env.")

        remote_csv = str(self.config.get("rdp_remote_csv_path") or "").strip()
        remote_path = PureWindowsPath(remote_csv)
        if not remote_csv:
            raise RemoteDesktopError(
                "Falta RDP_REMOTE_CSV_PATH en .env. Indica la ruta de cartola.csv "
                "dentro de la carpeta OneDrive sincronizada del equipo SAP."
            )
        if not remote_path.is_absolute() or remote_path.name.lower() != "cartola.csv":
            raise RemoteDesktopError(
                "RDP_REMOTE_CSV_PATH debe ser una ruta absoluta de Windows y terminar exactamente en cartola.csv."
            )

        local_sync_value = os.path.expandvars(str(self.config.get("onedrive_local_sync_dir") or "").strip())
        if not local_sync_value:
            raise RemoteDesktopError(
                "Falta ONEDRIVE_LOCAL_SYNC_DIR en .env. Indica la carpeta OneDrive sincronizada "
                "en el ordenador que ejecuta el scraper."
            )
        local_sync_dir = Path(local_sync_value).expanduser()
        if not local_sync_dir.is_absolute() or not local_sync_dir.is_dir():
            raise RemoteDesktopError(
                "ONEDRIVE_LOCAL_SYNC_DIR debe ser una carpeta local absoluta que ya exista "
                "y esté sincronizada en el equipo ejecutor."
            )

        control_dir_name = str(self.config.get("onedrive_control_dir_name") or "scraper-control").strip()
        if not control_dir_name or Path(control_dir_name).name != control_dir_name:
            raise RemoteDesktopError("ONEDRIVE_CONTROL_DIR_NAME debe ser un nombre de carpeta simple.")
        if not bool(self.config.get("rdp_fullscreen")):
            raise RemoteDesktopError(
                "RDP_FULLSCREEN debe estar en true para enviar de forma fiable los atajos de teclado a la sesión remota."
            )

        assets = Path(str(self.config.get("root"))) / "assets" / "rdp"
        required_assets = (
            assets / "CARGA_DATA_visual.bat",
            assets / "export_dtw_run.vbs",
            assets / "carga_data.png",
            assets / "sap_dtw_crash_dialog.png",
        )
        missing = [str(path) for path in required_assets if not path.is_file()]
        if missing:
            raise RemoteDesktopError(
                "Faltan archivos de automatización DTW: " + ", ".join(missing)
            )
        try:
            if self._sap_dtw_database_verifier is None:
                self._sap_dtw_database_verifier = SapDtwDatabaseVerifier(self.config, self.logger)
        except SapDtwDatabaseVerificationError as exc:
            raise RemoteDesktopError(str(exc)) from exc

    def prepare_dtw_database_verification(self) -> None:
        if self._sap_dtw_database_verifier is None:
            self.validate_automation_configuration()
        self.logger.info(
            "Verificación DTW preparada: cada BAT capturará el último LogID de OLOG antes "
            "de importar y consultará OLOG/LOG1 al terminar. No se reabrirá DTW para Log Manager."
        )

    def prepare_log_manager_baseline(self) -> None:
        self.prepare_dtw_database_verification()

    def process_cartola(
        self,
        csv_path: str,
        expected_records: int,
        company_name: str,
        company_rut: str,
        index: int,
        total: int,
        on_run_prepared: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, object]:
        if self._sap_dtw_database_verifier is None:
            self.validate_automation_configuration()
        source = Path(csv_path).resolve()
        if not source.is_file() or source.stat().st_size <= 0:
            raise RemoteDesktopError(f"No existe el CSV SAP o está vacío: {source}")
        if expected_records <= 0:
            raise RemoteDesktopError(
                f"La cartola de {company_name} no contiene registros para importar."
            )

        self.last_import_details = {
            "empresa": company_name,
            "empresa_rut": company_rut,
            "archivo_origen": str(source),
            "destino_remoto": str(self.config.get("rdp_remote_csv_path")),
            "movimientos_cartola_esperados": expected_records,
            "estado": "INICIADO",
            "metodo_transferencia": "ONEDRIVE",
            "metodo_verificacion": "DTW_MDB_OLOG_LOG1",
        }

        self.logger.info(
            f"Cartola SAP {index}/{total}: {company_name} ({expected_records} movimientos)."
        )
        file_hash = self._replace_remote_cartola(source)
        self.last_import_details["sha256"] = file_hash
        self.last_import_details["transferencia"] = "PUBLICADA_EN_ONEDRIVE"

        verifier = self._sap_dtw_database_verifier
        database_run = verifier.prepare_run(
            expected_records=expected_records,
            expected_csv_hash=file_hash,
        )
        self.last_import_details["run_id"] = database_run.run_id
        try:
            if on_run_prepared is not None:
                on_run_prepared(database_run.run_id)
            self.logger.info(
                "Manifiesto de DTW publicado en OneDrive. El BAT remoto verificará SHA-256, "
                "capturará la línea base OLOG, esperará la autorización de Python y ejecutará 3.xml."
            )
            self._open_carga_data()
            self.logger.info(
                "CARGA DATA ejecutado. Después de que DTW cierre, el BAT consultará dtw.mdb "
                "y publicará OLOG/LOG1 en OneDrive; OpenCV solo cerrará el aviso de bloqueo si aparece."
            )
            result = verifier.wait_for_completion(
                database_run,
                activate_rdp=self._focus_remote_session,
            )
            self.last_import_details.update({
                "registros_dtw": result.get("total"),
                "registros_exitosos": result.get("successful_records"),
                "registros_fallidos": result.get("failed_records"),
                "log_id": result.get("log_id"),
                "log_id_anterior": result.get("baseline_log_id"),
                "fecha_hora_dtw": result.get("datetime"),
                "usuario_sap": result.get("username"),
                "base_datos_sap": result.get("company_db"),
                "servidor_sap": result.get("server"),
                "modo_dtw": result.get("mode"),
                "detalle_log1": result.get("detail_count"),
                "detalle_log1_exitosos": result.get("detail_success"),
                "detalle_log1_fallidos": result.get("detail_failed"),
                "archivo_errores_dtw": result.get("error_file_path"),
                "codigo_salida_dtw": result.get("dtw_exit_code"),
                "dialogo_cierre_dtw": result.get("crash_dialog_detected"),
                "duracion_importacion_segundos": result.get("duration_seconds"),
                "estado_importacion": result.get("state"),
                "metodo_verificacion": result.get("verification_method"),
            })
            self.last_import_details["estado"] = "COMPLETADO"
            self.last_import_details["transferencia"] = "ONEDRIVE_SHA256_CONFIRMADO"
            self.logger.info(
                f"Importación DTW confirmada para {company_name}: LogID={result.get('log_id')}, "
                f"exitosos={result.get('successful_records')}/{result.get('total')}, "
                f"fallidos={result.get('failed_records')}."
            )
            if result.get("crash_dialog_detected"):
                self.logger.warning(
                    f"DTW mostró el diálogo de cierre inesperado después de la importación de {company_name}; "
                    "la ejecución quedó confirmada en OLOG/LOG1."
                )
            return dict(self.last_import_details)
        except SapDtwDatabaseVerificationError as exc:
            self._save_rdp_debug("sap_import_dtw_database_not_confirmed")
            raise RemoteDesktopError(str(exc)) from exc
        finally:
            verifier.cleanup(database_run)

    def _replace_remote_cartola(self, source: Path) -> str:
        sync_dir = Path(
            str(self.config.get("onedrive_local_sync_dir"))
        ).expanduser().resolve()
        if not sync_dir.is_dir():
            raise RemoteDesktopError(
                f"La carpeta OneDrive local no existe: {sync_dir}"
            )

        destination = sync_dir / "cartola.csv"
        temporary = sync_dir / f".cartola-{uuid.uuid4().hex}.uploading"
        try:
            payload = source.read_bytes()
            source_hash = hashlib.sha256(payload).hexdigest().upper()
            with temporary.open("wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            replace_error = None
            for attempt in range(10):
                try:
                    os.replace(temporary, destination)
                    replace_error = None
                    break
                except PermissionError as exc:
                    replace_error = exc
                    time.sleep(1.0)
            if replace_error is not None:
                raise replace_error
            final_hash = hashlib.sha256(destination.read_bytes()).hexdigest().upper()
            if final_hash != source_hash:
                raise RemoteDesktopError(
                    "El cartola.csv publicado en la carpeta OneDrive local no coincide "
                    "con el archivo generado."
                )
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise RemoteDesktopError(
                f"No se pudo publicar cartola.csv en la carpeta OneDrive: {exc}"
            ) from exc
        except RemoteDesktopError:
            temporary.unlink(missing_ok=True)
            raise

        self.logger.info(
            f"cartola.csv publicado en la carpeta OneDrive local ({len(payload)} bytes). "
            f"SHA-256 local={source_hash}; el BAT remoto verificará el archivo sincronizado."
        )
        return source_hash

    def _focus_remote_session(self) -> None:
        region = self._session_window_region()
        if region is not None:
            self._focus_rdp_surface(region)
        else:
            raise RemoteDesktopError(
                "No se pudo localizar la superficie de la sesión RDP para enviar comandos."
            )

    def _show_remote_desktop(self) -> None:
        try:
            import pyautogui
        except ImportError as exc:
            raise RemoteDesktopError("pyautogui no está instalado.") from exc

        self._focus_remote_session()
        region = self._session_window_region()
        if region is None:
            raise RemoteDesktopError("No se pudo medir la ventana RDP antes de mostrar el escritorio remoto.")

        screen_width, screen_height = pyautogui.size()
        left, top, width, height = region
        fullscreen = (
            left <= 4
            and top <= 4
            and width >= screen_width - 8
            and height >= screen_height - 8
        )
        if not fullscreen:
            self.logger.info(
                "La sesión RDP no ocupa toda la pantalla; se intentará alternar a pantalla completa."
            )
            self._focus_remote_session()
            pyautogui.hotkey("ctrl", "alt", "break")
            time.sleep(1.0)
            region = self._session_window_region()
            if region is None:
                raise RemoteDesktopError("No se pudo verificar RDP después de solicitar pantalla completa.")
            left, top, width, height = region
            fullscreen = (
                left <= 4
                and top <= 4
                and width >= screen_width - 8
                and height >= screen_height - 8
            )
            if not fullscreen:
                raise RemoteDesktopError(
                    f"RDP no quedó en pantalla completa ({width}x{height}; pantalla {screen_width}x{screen_height}). "
                    "Se evita enviar Win+D al equipo local."
                )

        self._focus_remote_session()
        pyautogui.hotkey("win", "d")
        time.sleep(0.8)
        self._focus_remote_session()

    def _dismiss_connection_dialogs(
        self,
        timeout: float = 20.0,
    ) -> None:
           
                                                                       
                            

                                                                            
           
        try:
            from pywinauto import Desktop
        except ImportError:
            self.logger.warning(
                "pywinauto no está instalado (pip install pywinauto); "
                "las advertencias de RDP deberán cerrarse manualmente."
            )
            return

        pending = dict(
            self._DIALOGS
        )

        end = time.monotonic() + timeout

        while pending and time.monotonic() < end:
            try:
                windows = Desktop(
                    backend="uia"
                ).windows()

            except Exception as exc:
                self.logger.warning(
                    f"No se pudo listar ventanas abiertas: {exc}"
                )
                time.sleep(0.5)
                continue

            for win in windows:
                try:
                    title = win.window_text().strip()
                except Exception:
                    continue

                button_text = pending.get(
                    title
                )

                if not button_text:
                    continue

                try:
                    win.set_focus()

                    button = None

                    for ctrl in win.descendants(
                        control_type="Button"
                    ):
                        try:
                            if (
                                ctrl.window_text().strip()
                                == button_text
                            ):
                                button = ctrl
                                break

                        except Exception:
                            continue

                    if button is None:
                        raise RuntimeError(
                            f'No se encontró el botón "{button_text}"'
                        )

                    button.click_input()

                    self.logger.info(
                        f'Cerrada ventana "{title}" '
                        f'pulsando "{button_text}".'
                    )

                    del pending[title]

                except Exception as exc:
                    self.logger.warning(
                        f'No se pudo pulsar "{button_text}" '
                        f'en "{title}": {exc}'
                    )

            if pending:
                time.sleep(0.5)

        if pending:
            self.logger.info(
                "No aparecieron (o ya se cerraron solas) las ventanas: "
                f"{', '.join(pending)}"
            )

    def _save_credentials(
        self,
        host: str,
        user: str,
        password: str,
        domain: Optional[str],
    ) -> None:
           
                                                           
           
        target = f"TERMSRV/{host}"

        full_user = (
            f"{domain}\\{user}"
            if domain
            else user
        )

        try:
            subprocess.run(
                [
                    "cmdkey.exe",
                    f"/generic:{target}",
                    f"/user:{full_user}",
                    f"/pass:{password}",
                ],
                check=True,
                capture_output=True,
            )

        except (
            OSError,
            subprocess.CalledProcessError,
        ) as exc:
            self.logger.warning(
                "No se pudo guardar la credencial RDP "
                f"en Credential Manager: {exc}"
            )

    def _write_rdp_file(
        self,
        host: str,
        user: str,
        domain: Optional[str],
    ) -> Path:

        port = self.config.get("rdp_port")
        width = self.config.get("rdp_width")
        height = self.config.get("rdp_height")
        fullscreen = bool(
            self.config.get("rdp_fullscreen")
        )
        admin = (
            1
            if self.config.get("rdp_admin")
            else 0
        )

        lines = [
            f"full address:s:{host}:{port}",
            f"screen mode id:i:{2 if fullscreen else 1}",
            f"desktopwidth:i:{width}",
            f"desktopheight:i:{height}",
            "session bpp:i:32",
            "use multimon:i:0",
            f"admin session:i:{admin}",
            "keyboardhook:i:2",
            "redirectclipboard:i:1",
            "prompt for credentials:i:0",
            "authentication level:i:2",
            "smart sizing:i:1",
        ]


        if user:
            full_user = (
                f"{domain}\\{user}"
                if domain
                else user
            )

            lines.append(
                f"username:s:{full_user}"
            )

        rdp_dir = (
            Path(
                str(
                    self.config.get("output_dir")
                )
            )
            / "rdp"
        )

        rdp_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        rdp_path = (
            rdp_dir
            / "sap-remote.rdp"
        )

        rdp_path.write_text(
            "\n".join(lines) + "\n",
            encoding="utf-8",
        )

        return rdp_path

    def _ensure_dpi_awareness(self) -> None:
           
                                                                     
           
        try:
            import ctypes

            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(
                    2
                )

            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()

        except Exception:
            pass

    def _screen_region(
        self,
    ) -> Tuple[int, int, int, int]:
        import pyautogui

        width, height = pyautogui.size()

        return (
            0,
            0,
            width,
            height,
        )

    def _centered_subregion(
        self,
        region: Tuple[int, int, int, int],
        width_fraction: float = 0.6,
        height_fraction: float = 0.6,
    ) -> Tuple[int, int, int, int]:

        left, top, width, height = region

        sub_w = max(
            1,
            int(width * width_fraction)
        )

        sub_h = max(
            1,
            int(height * height_fraction)
        )

        sub_left = (
            left
            + (width - sub_w) // 2
        )

        sub_top = (
            top
            + (height - sub_h) // 2
        )

        return (
            sub_left,
            sub_top,
            sub_w,
            sub_h,
        )

    def _is_fullscreen(self) -> bool:
        return bool(
            getattr(
                self,
                "_fullscreen_active",
                False,
            )
            or self.config.get("rdp_fullscreen")
        )

    def _find_rdp_window(self):
        try:
            from pywinauto import Desktop
        except ImportError as exc:
            raise RemoteDesktopError(
                "pywinauto es necesario para activar y verificar la ventana RDP."
            ) from exc

        host = str(self.config.get("rdp_host") or "").strip().lower()
        candidates = []
        try:
            windows = Desktop(backend="win32").windows()
        except Exception as exc:
            raise RemoteDesktopError(
                f"No se pudieron enumerar las ventanas para localizar RDP: {exc}"
            ) from exc

        for win in windows:
            try:
                title = win.window_text().strip()
                rect = win.rectangle()
            except Exception:
                continue
            if not title or title in self._DIALOGS:
                continue
            low = title.lower()
            host_match = bool(host and host in low)
            remote_title = (
                "escritorio remoto" in low
                or "remote desktop" in low
                or "mstsc" in low
            )
            if host and not host_match:
                continue
            if not host and not remote_title:
                continue
            if rect.width() < 500 or rect.height() < 300:
                continue
            score = 100 if host_match else 60
            score += min(rect.width() * rect.height() // 100000, 20)
            candidates.append((score, win, title))

        if not candidates:
            target = host or "la sesión RDP configurada"
            raise RemoteDesktopError(
                f"No se encontró una ventana RDP correspondiente a {target!r}. "
                "No se enviarán clics al escritorio local."
            )

        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1], candidates[0][2]

    @staticmethod
    def _foreground_window_title():
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, ""
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return int(hwnd), buffer.value.strip()

    def _activate_rdp_window(self, win, expected_title: str) -> str:
        import ctypes
        user32 = ctypes.windll.user32
        try:
            hwnd = int(win.handle)
        except Exception as exc:
            raise RemoteDesktopError(
                f"No se pudo obtener el identificador de la ventana RDP: {exc}"
            ) from exc

        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
        except Exception:
            pass
        try:
            win.set_focus()
        except Exception as exc:
            self.logger.warning(f"pywinauto no pudo activar RDP inicialmente: {exc}")
        try:
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

        host = str(self.config.get("rdp_host") or "").strip().lower()
        deadline = time.monotonic() + 3.0
        last_title = ""
        while time.monotonic() < deadline:
            foreground_hwnd, last_title = self._foreground_window_title()
            foreground_low = last_title.lower()
            if foreground_hwnd == hwnd or (
                host and host in foreground_low
            ):
                self.logger.info(
                    f"Sesión RDP confirmada en primer plano: {last_title or expected_title!r}."
                )
                return last_title or expected_title
            time.sleep(0.15)

        raise RemoteDesktopError(
            "La ventana RDP fue localizada, pero no quedó en primer plano. "
            f"Ventana RDP={expected_title!r}; ventana activa={last_title!r}. "
            "Se cancela el clic para evitar actuar sobre el equipo ejecutor."
        )

    def _session_window_region(
        self,
    ) -> Optional[Tuple[int, int, int, int]]:
        try:
            win, title = self._find_rdp_window()
            self._activate_rdp_window(win, title)
            rect = win.rectangle()
            import pyautogui
            screen_width, screen_height = pyautogui.size()
            left = max(0, int(rect.left))
            top = max(0, int(rect.top))
            right = min(screen_width, int(rect.right))
            bottom = min(screen_height, int(rect.bottom))
            width = right - left
            height = bottom - top
            if width < 500 or height < 300:
                raise RemoteDesktopError(
                    f"La ventana RDP tiene un área visible insuficiente: {width}x{height}."
                )
            self.logger.info(
                f"Superficie RDP activa: {title!r}, región=({left},{top},{width},{height}), "
                f"pantalla local={screen_width}x{screen_height}."
            )
            return left, top, width, height
        except RemoteDesktopError:
            raise
        except Exception as exc:
            self.logger.warning(f"No se pudo obtener la superficie RDP: {exc}")
            return None

    def _wait_for_rdp_session(
        self,
        timeout: float = 90.0,
    ) -> bool:
           
                                                            
           
        try:
            from pywinauto import Desktop

        except ImportError:
            self.logger.warning(
                "pywinauto no está instalado; "
                "se esperará 15s antes de continuar con RDP."
            )

            time.sleep(15)

            return True

        host = str(
            self.config.get("rdp_host")
            or ""
        ).lower()

        end = (
            time.monotonic()
            + timeout
        )

        seen = False

        self.logger.info(
            "Esperando que mstsc termine "
            "de establecer la sesión RDP..."
        )

        while time.monotonic() < end:

            try:
                windows = Desktop(
                    backend="win32"
                ).windows()

            except Exception:
                time.sleep(1)
                continue

            for win in windows:
                try:
                    title = win.window_text().strip()
                    rect = win.rectangle()

                except Exception:
                    continue

                low = title.lower()

                if title in self._DIALOGS:
                    continue

                looks_like_rdp = (
                    (
                        host
                        and host in low
                    )
                    or "escritorio remoto" in low
                    or "remote desktop" in low
                    or "mstsc" in low
                )

                if (
                    looks_like_rdp
                    and rect.width() >= 500
                    and rect.height() >= 300
                ):
                    seen = True

                    self.logger.info(
                        f"Ventana RDP detectada: '{title}' "
                        f"({rect.width()}x{rect.height()})."
                    )

                    try:
                        win.set_focus()
                    except Exception:
                        pass

                    return True

            time.sleep(1)

        if not seen:
            raise RemoteDesktopError(
                "mstsc.exe se inició, pero no se detectó "
                "una ventana de sesión RDP dentro del "
                "tiempo esperado."
            )

        return True

    def _activate_fullscreen_after_connect(
        self,
    ) -> bool:

        try:
            from pywinauto import Desktop

        except ImportError:
            self.logger.warning(
                "No se pudo enfocar mstsc mediante pywinauto; "
                "no se forzará fullscreen."
            )
            return False

        host = str(
            self.config.get("rdp_host")
            or ""
        ).lower()

        try:
            windows = Desktop(
                backend="win32"
            ).windows()

        except Exception as exc:
            self.logger.warning(
                f"No se pudo listar mstsc para fullscreen: {exc}"
            )
            return False

        target = None

        for win in windows:
            try:
                title = win.window_text().strip()
                low = title.lower()

                if title in self._DIALOGS:
                    continue

                if (
                    (
                        host
                        and host in low
                    )
                    or "escritorio remoto" in low
                    or "remote desktop" in low
                    or "mstsc" in low
                ):
                    target = win
                    break

            except Exception:
                continue

        if target is None:
            self.logger.warning(
                "No se encontró la ventana mstsc "
                "para activar fullscreen."
            )
            return False

        try:
            target.set_focus()

            time.sleep(0.5)

            import pyautogui

            pyautogui.hotkey(
                "ctrl",
                "alt",
                "break",
            )

            time.sleep(2.0)

            self._fullscreen_active = True

            self.logger.info(
                "RDP cambiado a pantalla completa "
                "después de conectar."
            )

            return True

        except Exception as exc:
            self.logger.warning(
                "No se pudo activar fullscreen "
                f"después de conectar: {exc}"
            )
            return False

    def _force_fullscreen(self) -> bool:
        return self._activate_fullscreen_after_connect()

    def _focus_rdp_surface(
        self,
        region: Optional[Tuple[int, int, int, int]] = None,
    ) -> None:
        win, title = self._find_rdp_window()
        self._activate_rdp_window(win, title)

    @staticmethod
    def _click_absolute(
        x: int,
        y: int,
        double: bool = False,
    ) -> None:

        import pyautogui

        pyautogui.moveTo(
            x,
            y,
            duration=0.20,
        )

        if double:
            pyautogui.doubleClick(
                x,
                y,
                interval=0.16,
            )
            return

        pyautogui.click(
            x,
            y,
        )

    def _match_image_multiscale(
        self,
        templates: str,
        confidence: float,
        region,
        scale_range: Optional[Tuple[float, ...]] = None,
    ):
           
                                                             
           
        import cv2
        import numpy as np
        import pyautogui

        template_list = [templates] if templates else []

        template_list = [
            t
            for t in template_list
            if t
            and os.path.isfile(t)
        ]

        if not template_list:
            self.logger.warning(
                "No hay plantillas válidas "
                "para buscar en pantalla."
            )
            return None

        shot = pyautogui.screenshot(
            region=region
        )

        screen_bgr = cv2.cvtColor(
            np.array(shot),
            cv2.COLOR_RGB2BGR,
        )

        regions = [(screen_bgr, 0, 0)]

        best = None
        best_template = None

        scales = (
            scale_range
            or (
                0.50,
                0.60,
                0.70,
                0.80,
                0.90,
                1.00,
                1.10,
                1.20,
                1.30,
                1.50,
                1.75,
                2.00,
                2.25,
                2.50,
            )
        )

        for template in template_list:

            templ_bgr = cv2.imread(
                template,
                cv2.IMREAD_COLOR,
            )

            if templ_bgr is None:
                self.logger.warning(
                    f"No se pudo leer la plantilla: {template}"
                )
                continue

            for screen, ox, oy in regions:

                screen_gray = cv2.cvtColor(
                    screen,
                    cv2.COLOR_BGR2GRAY,
                )

                templ_gray = cv2.cvtColor(
                    templ_bgr,
                    cv2.COLOR_BGR2GRAY,
                )

                screen_match = screen_gray
                templ_match = templ_gray

                for scale in scales:

                    w = max(
                        8,
                        int(
                            templ_match.shape[1]
                            * scale
                        ),
                    )

                    h = max(
                        8,
                        int(
                            templ_match.shape[0]
                            * scale
                        ),
                    )

                    if (
                        w
                        >= screen_match.shape[1]
                        or h
                        >= screen_match.shape[0]
                    ):
                        continue

                    resized = cv2.resize(
                        templ_match,
                        (w, h),
                        interpolation=(
                            cv2.INTER_CUBIC
                            if scale > 1
                            else cv2.INTER_AREA
                        ),
                    )

                    result = cv2.matchTemplate(
                        screen_match,
                        resized,
                        cv2.TM_CCOEFF_NORMED,
                    )

                    _, score, _, max_loc = cv2.minMaxLoc(
                        result
                    )

                    candidate = (
                        float(score),
                        max_loc,
                        w,
                        h,
                        scale,
                        ox,
                        oy,
                    )

                    if (
                        best is None
                        or candidate[0]
                        > best[0]
                    ):
                        best = candidate
                        best_template = template

        if (
            not best
            or best[0] < confidence
        ):
            return None

        (
            score,
            (x, y),
            w,
            h,
            scale,
            ox,
            oy,
        ) = best

        self.logger.info(
            f"Coincidencia visual: "
            f"{Path(best_template).name} "
            f"score={score:.3f} "
            f"scale={scale:.2f}"
        )

        left, top, _, _ = region

        self._last_match_scale = float(
            scale
        )

        return (
            left
            + ox
            + x
            + w // 2,
            top
            + oy
            + y
            + h // 2,
        )

    def _save_rdp_debug(
        self,
        tag: str,
        region=None,
    ) -> None:
        try:
            import pyautogui

            debug_dir = (
                Path(
                    str(
                        self.config.get(
                            "output_dir"
                        )
                    )
                )
                / "rdp-debug"
            )

            debug_dir.mkdir(
                parents=True,
                exist_ok=True,
            )

            if region:
                shot = pyautogui.screenshot(
                    region=region
                )
            else:
                shot = pyautogui.screenshot()

            path = (
                debug_dir
                / f"{tag}_{int(time.time())}.png"
            )

            shot.save(path)

            self.logger.info(
                f"Captura RDP guardada para diagnóstico: {path}"
            )

        except Exception as exc:
            self.logger.warning(
                f"No se pudo guardar captura RDP: {exc}"
            )

    def _open_carga_data(
        self,
    ) -> None:
        try:
            import pyautogui
        except ImportError as exc:
            raise RemoteDesktopError("pyautogui no está instalado; no se puede ejecutar CARGA DATA.") from exc

        self._focus_remote_session()
        verifier = self._sap_dtw_database_verifier
        if verifier is not None:
            verifier.dismiss_stale_crash_dialog(activate_rdp=self._focus_remote_session)
        self._show_remote_desktop()
        template = str(self.config.get("carga_data_icon_template") or "").strip()
        if not template or not os.path.isfile(template):
            raise RemoteDesktopError(f"No existe la plantilla del ícono CARGA DATA: {template}")

        timeout = float(self.config.get("carga_data_wait_timeout") or 30)
        confidence = float(self.config.get("carga_data_confidence") or 0.85)
        double = bool(self.config.get("carga_data_double_click"))
        self.logger.info(
            "Buscando CARGA DATA exclusivamente dentro de la ventana RDP activa. "
            f"Plantilla: {template}"
        )

        deadline = time.monotonic() + timeout
        last_region = None
        while time.monotonic() < deadline:
            region = self._session_window_region()
            last_region = region
            if region is None:
                time.sleep(0.5)
                continue

            location = self._match_image_multiscale(template, confidence, region)
            if location is None:
                time.sleep(0.5)
                continue

            self._focus_rdp_surface(region)
            refreshed_region = self._session_window_region()
            if refreshed_region is None:
                raise RemoteDesktopError("Se perdió la ventana RDP antes del clic en CARGA DATA.")

            refreshed_location = self._match_image_multiscale(
                template,
                confidence,
                refreshed_region,
            )
            if refreshed_location is None:
                self.logger.warning(
                    "La coincidencia inicial de CARGA DATA no se mantuvo tras activar RDP; "
                    "se descarta y se vuelve a buscar."
                )
                time.sleep(0.5)
                continue

            self._focus_rdp_surface(refreshed_region)
            self._save_rdp_debug("carga_data_before_click", refreshed_region)
            self._click_absolute(*refreshed_location, double=double)
            self.logger.info(
                f"Doble clic enviado a CARGA DATA dentro de RDP ({refreshed_location[0]},{refreshed_location[1]}). "
                "La ejecución real se confirmará mediante las señales OneDrive del BAT, no por el clic."
            )

            post_click_wait = float(self.config.get("carga_data_post_click_seconds") or 0.8)
            if post_click_wait > 0:
                time.sleep(post_click_wait)
            self._save_rdp_debug("carga_data_after_click", refreshed_region)
            return

        self._save_rdp_debug("carga_data_not_found_or_not_active", last_region)
        raise RemoteDesktopError(
            "No se confirmó CARGA DATA dentro de la ventana RDP activa. "
            f"Última región={last_region}. No se envió el clic."
        )

