from __future__ import annotations

import hashlib
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Dict, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


class SapLogManagerVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class SapLogRun:
    run_id: str
    expected_records: int
    expected_csv_hash: str
    started_at: datetime
    job_path: Path
    ready_path: Path
    error_path: Path
    baseline_log_id_signature: Optional[str] = None


class SapLogManagerVerifier:
    def __init__(self, config, logger) -> None:
        self.config = config
        self.logger = logger
        assets = Path(str(config.get("root"))) / "assets" / "rdp"
        self.crash_template_path = assets / "sap_dtw_crash_dialog.png"
        self.log_button_template_path = assets / "sap_log_manager_button.png"
        self.log_header_template_path = assets / "sap_log_manager_header.png"
        self.refresh_template_path = assets / "sap_log_manager_refresh.png"
        self.static_templates = {
            field: tuple(
                assets / f"sap_log_row_{field}_{state}.png"
                for state in ("selected", "normal")
            )
            for field in ("user", "company", "server", "mode", "status")
        }
        required = (
            self.crash_template_path,
            self.log_button_template_path,
            self.log_header_template_path,
            self.refresh_template_path,
        ) + tuple(path for group in self.static_templates.values() for path in group)
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise SapLogManagerVerificationError(
                "Faltan plantillas visuales de DTW Log Manager: " + ", ".join(missing)
            )
        self.crash_template = self._load_gray(self.crash_template_path)
        self.log_button_template = self._load_gray(self.log_button_template_path)
        self.log_header_template = self._load_gray(self.log_header_template_path)
        self.refresh_template = self._load_gray(self.refresh_template_path)
        self.static_templates_gray = {
            field: tuple(self._load_gray(path) for path in paths)
            for field, paths in self.static_templates.items()
        }
        self.font_paths = self._font_paths()
        self.text_cache: Dict[str, Tuple[np.ndarray, ...]] = {}
        self.baseline_log_id_signature: Optional[str] = None
        if not self.font_paths:
            raise SapLogManagerVerificationError(
                "No se encontraron fuentes del sistema para la comparación visual de Log Manager."
            )

    @staticmethod
    def _load_gray(path: Path) -> np.ndarray:
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise SapLogManagerVerificationError(f"No se pudo cargar la plantilla: {path}")
        return image

    @staticmethod
    def _font_paths() -> Tuple[str, ...]:
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        names = (
            "micross.ttf",
            "arial.ttf",
            "arialbd.ttf",
            "tahoma.ttf",
            "tahomabd.ttf",
            "segoeui.ttf",
            "segoeuib.ttf",
        )
        return tuple(str(fonts / name) for name in names if (fonts / name).is_file())

    def capture_initial_baseline(self, activate_rdp=None) -> Optional[str]:
        started = time.monotonic()
        self.logger.info(
            "Preparando línea base de DTW Log Manager antes de importar: "
            "se abrirá DTW, se iniciará sesión y se capturará el identificador de la última importación existente."
        )
        self._launch_interactive_dtw(activate_rdp)
        self._login_to_dtw()
        self._open_log_manager()
        frame = self._capture_frame()
        signature = self._extract_latest_log_id_signature(frame)
        if signature:
            self.baseline_log_id_signature = signature
            self.logger.info(
                "Línea base de Log Manager capturada. La nueva importación deberá generar "
                "un Log ID superior diferente del existente."
            )
        else:
            self.logger.warning(
                "Log Manager no mostró una fila previa para crear línea base; "
                "se verificará la nueva fila por fecha, empresa, servidor, estado y cantidades."
            )
        self._save_frame(frame, "sap_dtw_log_manager_baseline")
        self._close_dtw_after_verification()
        self.logger.info(
            f"Línea base DTW preparada en {time.monotonic() - started:.1f}s; "
            "escritorio listo para CARGA DATA."
        )
        return self.baseline_log_id_signature

    def prepare_run(self, expected_records: int, expected_csv_hash: str) -> SapLogRun:
        if expected_records <= 0:
            raise SapLogManagerVerificationError("La cantidad esperada debe ser mayor que cero.")
        if len(expected_csv_hash) != 64:
            raise SapLogManagerVerificationError("El SHA-256 de cartola.csv no es válido.")
        sync_dir = Path(str(self.config.get("onedrive_local_sync_dir"))).expanduser().resolve()
        control_name = str(self.config.get("onedrive_control_dir_name") or "scraper-control").strip()
        control_dir = sync_dir / control_name
        control_dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex
        job_path = control_dir / "sap-visual-job.txt"
        ready_path = control_dir / "sap-visual-ready.txt"
        error_path = control_dir / "sap-visual-error.txt"
        for stale in (ready_path, error_path):
            stale.unlink(missing_ok=True)
        payload = f"{run_id}\n{expected_csv_hash.upper()}\n{expected_records}\n"
        temporary = control_dir / f"sap-visual-job-{run_id}.tmp"
        try:
            temporary.write_text(payload, encoding="ascii", newline="\n")
            os.replace(temporary, job_path)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise SapLogManagerVerificationError(
                f"No se pudo publicar el manifiesto de importación en OneDrive: {exc}"
            ) from exc
        return SapLogRun(
            run_id=run_id,
            expected_records=expected_records,
            expected_csv_hash=expected_csv_hash.upper(),
            started_at=datetime.now(),
            job_path=job_path,
            ready_path=ready_path,
            error_path=error_path,
            baseline_log_id_signature=self.baseline_log_id_signature,
        )

    def wait_for_completion(self, run: SapLogRun, activate_rdp=None) -> Dict[str, object]:
        try:
            import pyautogui
        except ImportError as exc:
            raise SapLogManagerVerificationError("PyAutoGUI no está instalado.") from exc
        started_monotonic = time.monotonic()
        self.logger.info(
            "Verificación SAP mediante DTW Log Manager: se esperará el cierre de la importación, "
            "se reabrirá DTW, se iniciará sesión y se verificará la última ejecución."
        )
        self._wait_for_batch_ready(run)
        self._wait_and_dismiss_crash_dialog()
        self._launch_interactive_dtw(activate_rdp)
        self._login_to_dtw()
        self._open_log_manager()
        result = self._verify_latest_log_row(run)
        result["duration_seconds"] = round(time.monotonic() - started_monotonic, 2)
        result["csv_sha256"] = run.expected_csv_hash
        result["csv_verified"] = True
        result["crash_dialog_detected"] = True
        result["verification_method"] = "OPENCV_DTW_LOG_MANAGER"
        result["state"] = "COMPLETADO_LOG_MANAGER"
        self.logger.info(
            "Importación confirmada en DTW Log Manager: "
            f"{result['successful_records']}/{run.expected_records}, "
            f"fallidos={result['failed_records']}, "
            f"firma visual del Log ID={result.get('log_id_fingerprint', 'no disponible')}."
        )
        self._save_capture("sap_dtw_log_manager_verified")
        self._close_dtw_after_verification()
        result["dtw_closed_after_verification"] = True
        return result

    def _wait_for_batch_ready(self, run: SapLogRun) -> None:
        timeout = float(self.config.get("onedrive_sync_timeout") or 300)
        deadline = time.monotonic() + timeout
        last_log = 0.0
        while time.monotonic() < deadline:
            error = self._read_marker(run.error_path, run.run_id)
            if error:
                raise SapLogManagerVerificationError(
                    "El BAT remoto no pudo preparar la importación: " + error
                )
            if self._read_ready(run):
                self.logger.info("El equipo SAP confirmó cartola.csv mediante SHA-256.")
                return
            now = time.monotonic()
            if now - last_log >= 10:
                self.logger.info(
                    "Esperando confirmación de OneDrive y validación SHA-256 en el equipo SAP."
                )
                last_log = now
            time.sleep(0.5)
        self._save_capture("sap_dtw_log_manager_no_ready")
        raise SapLogManagerVerificationError(
            "No se recibió la confirmación SHA-256 del BAT remoto dentro del tiempo configurado."
        )

    def _wait_and_dismiss_crash_dialog(self) -> None:
        timeout = float(self.config.get("dtw_crash_dialog_timeout") or 1800)
        poll = max(0.15, float(self.config.get("rdp_visual_poll_seconds") or 0.25))
        deadline = time.monotonic() + timeout
        last_log = 0.0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            match = self._locate_template(
                frame,
                self.crash_template,
                float(self.config.get("rdp_visual_crash_confidence") or 0.72),
                (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25, 1.4),
            )
            if match is not None:
                self._save_frame(frame, "sap_dtw_crash_dialog_before_logon")
                if not self._dismiss_crash_dialog(match):
                    raise SapLogManagerVerificationError(
                        "Se detectó el cierre inesperado de DTW, pero no se pudo cerrar el diálogo."
                    )
                return
            now = time.monotonic()
            if now - last_log >= 10:
                self.logger.info("Esperando que DTW termine y muestre el diálogo de cierre esperado.")
                last_log = now
            time.sleep(poll)
        self._save_capture("sap_dtw_crash_dialog_not_seen")
        raise SapLogManagerVerificationError(
            "No apareció el diálogo de cierre de DTW dentro del plazo. No se abrirá otra sesión "
            "ni se consultará un registro anterior como si fuera el actual."
        )

    def _dismiss_crash_dialog(self, match) -> bool:
        import pyautogui
        x, y, width, height, _ = match
        pyautogui.click(x + int(width * 0.55), y + int(height * 0.70))
        deadline = time.monotonic() + 8
        confidence = float(self.config.get("rdp_visual_crash_confidence") or 0.72)
        while time.monotonic() < deadline:
            time.sleep(0.2)
            frame = self._capture_frame()
            if self._locate_template(
                frame,
                self.crash_template,
                confidence,
                (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25, 1.4),
            ) is None:
                self.logger.info("Se cerró el diálogo de cierre inesperado de DTW.")
                return True
        self._save_capture("sap_dtw_crash_dialog_still_open")
        return False

    def _launch_interactive_dtw(self, activate_rdp=None) -> None:
        import pyautogui
        exe = str(
            self.config.get("dtw_exe_path")
            or r"C:\Program Files\SAP\Data Transfer Workbench\DTW.exe"
        ).strip()
        if not exe:
            raise SapLogManagerVerificationError("Falta DTW_EXE_PATH en .env.")
        remote_exe = PureWindowsPath(exe)
        if not remote_exe.is_absolute() or remote_exe.suffix.lower() != ".exe":
            raise SapLogManagerVerificationError(
                "DTW_EXE_PATH debe ser una ruta absoluta del equipo SAP remoto y terminar en .exe. "
                r"Ejemplo: C:\Program Files\SAP\Data Transfer Workbench\DTW.exe."
            )
        if activate_rdp:
            activate_rdp()
        screen_width, screen_height = pyautogui.size()
        pyautogui.click(screen_width // 2, screen_height // 2)
        time.sleep(0.3)
        self.logger.info("Abriendo DTW nuevamente para consultar Log Manager.")
        pyautogui.hotkey("win", "r")
        time.sleep(0.8)
        pyautogui.write(f'"{exe}"', interval=0.015)
        pyautogui.press("enter")
        time.sleep(float(self.config.get("dtw_login_start_wait") or 5.0))
        self._save_capture("sap_dtw_interactive_started")

    def _login_to_dtw(self) -> None:
        import pyautogui
        fields = [
            item.strip().lower()
            for item in str(
                self.config.get("dtw_login_field_order") or "server,company,user,password"
            ).split(",")
            if item.strip()
        ]
        values = {
            "server": str(self.config.get("dtw_server") or "").strip(),
            "company": str(self.config.get("dtw_company_db") or "").strip(),
            "user": str(self.config.get("dtw_sap_user") or "").strip(),
            "password": str(self.config.get("dtw_sap_password") or ""),
        }
        allowed = {"server", "company", "user", "password"}
        if (
            not fields
            or any(field not in allowed for field in fields)
            or len(fields) != len(set(fields))
            or not {"company", "user", "password"}.issubset(fields)
        ):
            raise SapLogManagerVerificationError(
                "DTW_LOGIN_FIELD_ORDER debe incluir company,user,password y puede incluir server. "
                "Ejemplo: server,company,user,password."
            )
        missing = [field for field in fields if not values[field]]
        if missing:
            names = ["DTW_SAP_PASSWORD" if field == "password" else f"DTW_{field.upper()}" for field in missing]
            raise SapLogManagerVerificationError(
                "Faltan variables .env para iniciar sesión en DTW: " + ", ".join(names)
            )
        confidence = float(self.config.get("dtw_log_button_confidence") or 0.68)
        header_confidence = float(self.config.get("dtw_log_header_confidence") or 0.68)
        scales = (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25, 1.4)
        frame = self._capture_frame()
        already_logged_in = (
            self._locate_template(frame, self.log_header_template, header_confidence, scales) is not None
            or self._locate_template(frame, self.log_button_template, confidence, scales) is not None
        )
        if already_logged_in:
            self.logger.info("DTW ya está autenticado; se omite el ingreso de credenciales.")
            return
        self._save_frame(frame, "sap_dtw_login_form_before_input")
        initial_tabs = max(0, int(self.config.get("dtw_login_initial_tabs") or 0))
        interval = max(0.005, float(self.config.get("dtw_login_key_interval") or 0.025))
        use_clipboard = bool(self.config.get("dtw_login_use_clipboard", True))
        clipboard = None
        if use_clipboard:
            try:
                import pyperclip
                clipboard = pyperclip
            except ImportError as exc:
                raise SapLogManagerVerificationError(
                    "DTW_LOGIN_USE_CLIPBOARD=true requiere pyperclip. Ejecuta py -m pip install pyperclip."
                ) from exc
        self.logger.info(
            "Introduciendo credenciales de DTW mediante navegación por teclado. "
            "No se registrará la contraseña. Orden de campos: " + ",".join(fields) + "."
        )
        try:
            for _ in range(initial_tabs):
                pyautogui.press("tab")
            for index, field in enumerate(fields):
                pyautogui.hotkey("ctrl", "a")
                if clipboard is not None:
                    clipboard.copy(values[field])
                    pyautogui.hotkey("ctrl", "v")
                    time.sleep(0.35)
                    clipboard.copy("")
                else:
                    pyautogui.write(values[field], interval=interval)
                if index < len(fields) - 1:
                    pyautogui.press("tab")
            pyautogui.press("enter")
        finally:
            if clipboard is not None:
                try:
                    clipboard.copy("")
                except Exception:
                    pass
        timeout = float(self.config.get("dtw_login_timeout") or 45)
        deadline = time.monotonic() + timeout
        last_log = 0.0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            if self._locate_template(frame, self.log_header_template, header_confidence, scales) is not None:
                self.logger.info("Inicio de sesión DTW confirmado: Log Manager ya estaba abierto.")
                return
            if self._locate_template(frame, self.log_button_template, confidence, scales) is not None:
                self.logger.info("Inicio de sesión DTW confirmado: se detectó la barra principal.")
                return
            now = time.monotonic()
            if now - last_log >= 5:
                self.logger.info("Esperando confirmación visual del inicio de sesión DTW.")
                last_log = now
            time.sleep(0.5)
        self._save_capture("sap_dtw_login_not_confirmed")
        raise SapLogManagerVerificationError(
            "DTW no mostró su barra principal después de introducir las credenciales. "
            "Comprueba DTW_LOGIN_FIELD_ORDER y DTW_LOGIN_INITIAL_TABS; se guardó una captura "
            "en output/rdp-debug para ajustar la navegación del formulario."
        )

    def _open_log_manager(self) -> None:
        import pyautogui
        confidence = float(self.config.get("dtw_log_button_confidence") or 0.68)
        header_confidence = float(self.config.get("dtw_log_header_confidence") or 0.68)
        refresh_confidence = float(self.config.get("dtw_log_refresh_confidence") or 0.82)
        scales = (0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5)
        frame = self._capture_frame()
        header = self._locate_template(frame, self.log_header_template, header_confidence, scales)
        if header is None:
            button = self._locate_template(frame, self.log_button_template, confidence, scales)
            if button is None:
                self._save_frame(frame, "sap_dtw_log_manager_button_not_found")
                raise SapLogManagerVerificationError(
                    "Se inició sesión en DTW, pero OpenCV no reconoció el botón Log Manager."
                )
            x, y, width, height, score = button
            self.logger.info(f"Botón Log Manager reconocido visualmente (score={score:.3f}).")
            pyautogui.click(x + width // 2, y + height // 2)
            timeout = float(self.config.get("dtw_log_manager_timeout") or 30)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                frame = self._capture_frame()
                header = self._locate_template(frame, self.log_header_template, header_confidence, scales)
                if header is not None:
                    break
                time.sleep(0.35)
            if header is None:
                self._save_capture("sap_dtw_log_manager_not_open")
                raise SapLogManagerVerificationError(
                    "DTW no abrió Log Manager dentro del tiempo configurado."
                )
            self.logger.info("Log Manager abierto y tabla de ejecuciones detectada.")
        else:
            self.logger.info("Log Manager ya estaba abierto; se actualizará la lista de ejecuciones.")
            frame = self._capture_frame()

        refresh = self._locate_template(
            frame,
            self.refresh_template,
            refresh_confidence,
            scales,
        )
        if refresh is None:
            frame = self._capture_frame()
            refresh = self._locate_template(
                frame,
                self.refresh_template,
                refresh_confidence,
                scales,
            )
        if refresh is None:
            self._save_capture("sap_dtw_log_manager_refresh_not_found")
            raise SapLogManagerVerificationError(
                "Log Manager está abierto, pero no se reconoció el botón para actualizar los registros."
            )
        rx, ry, rw, rh, score = refresh
        pyautogui.click(rx + rw // 2, ry + rh // 2)
        self.logger.info(f"Lista de Log Manager actualizada visualmente (score={score:.3f}).")
        time.sleep(1.0)

    def _close_dtw_after_verification(self) -> None:
        import pyautogui
        icon_path = Path(str(self.config.get("carga_data_icon_template") or ""))
        if not icon_path.is_file():
            raise SapLogManagerVerificationError(
                "No existe la plantilla CARGA DATA para comprobar el retorno al escritorio remoto."
            )
        desktop_template = self._load_gray(icon_path)
        confidence = float(self.config.get("carga_data_confidence") or 0.88)
        scales = (0.75, 0.85, 0.95, 1.0, 1.05, 1.1, 1.2, 1.3)
        app_scales = (0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5)
        timeout = float(self.config.get("dtw_close_timeout") or 15)
        deadline = time.monotonic() + timeout
        attempts = 0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            if self._locate_template(frame, desktop_template, confidence, scales) is not None:
                self.logger.info("DTW cerrado; se confirmó visualmente el retorno al escritorio remoto.")
                return
            app_visible = (
                self._locate_template(
                    frame,
                    self.log_header_template,
                    float(self.config.get("dtw_log_header_confidence") or 0.68),
                    app_scales,
                ) is not None
                or self._locate_template(
                    frame,
                    self.log_button_template,
                    float(self.config.get("dtw_log_button_confidence") or 0.68),
                    app_scales,
                ) is not None
            )
            if app_visible and attempts < 2:
                pyautogui.hotkey("alt", "f4")
                attempts += 1
                self.logger.info(
                    f"Cerrando ventana DTW después de verificar Log Manager ({attempts}/2)."
                )
                time.sleep(0.8)
            else:
                time.sleep(0.35)
        self._save_capture("sap_dtw_not_returned_to_desktop")
        raise SapLogManagerVerificationError(
            "La importación fue reconocida en Log Manager, pero no se pudo confirmar "
            "el retorno al escritorio remoto. La siguiente cartola no se ejecutará."
        )

    def _verify_latest_log_row(self, run: SapLogRun) -> Dict[str, object]:
        timeout = float(self.config.get("dtw_log_row_verify_timeout") or 30)
        poll = max(0.25, float(self.config.get("dtw_log_row_verify_poll_seconds") or 0.75))
        deadline = time.monotonic() + timeout
        consecutive_matches = 0
        last_scores = None
        last_frame = None
        last_log = 0.0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            last_frame = frame
            checks, scores, log_id_signature = self._analyze_latest_log_row(run, frame)
            last_scores = scores
            if all(checks.values()):
                consecutive_matches += 1
                if consecutive_matches >= 2:
                    self._save_frame(frame, "sap_dtw_log_manager_verified_row")
                    self.baseline_log_id_signature = log_id_signature
                    return {
                        "processed": run.expected_records,
                        "total": run.expected_records,
                        "successful_records": run.expected_records,
                        "failed_records": 0,
                        "errors_detected": 0,
                        "state": "SUCCEEDED",
                        "verification_method": "OPENCV_DTW_LOG_MANAGER",
                        "visual_scores": scores,
                        "log_id_fingerprint": log_id_signature[:16],
                        "company_db": str(self.config.get("dtw_company_db") or ""),
                        "server": str(self.config.get("dtw_server") or ""),
                    }
            else:
                consecutive_matches = 0
            now = time.monotonic()
            if now - last_log >= 5:
                failed = [name for name, passed in checks.items() if not passed]
                self.logger.info(
                    "Esperando el registro de la importación actual en Log Manager; "
                    f"pendiente de reconocer: {', '.join(failed) if failed else 'estabilización visual'}. "
                    + ", ".join(f"{name}={value:.3f}" for name, value in scores.items())
                )
                last_log = now
            time.sleep(poll)
        if last_frame is not None:
            self._save_frame(last_frame, "sap_dtw_log_manager_latest_row_not_confirmed")
        raise SapLogManagerVerificationError(
            "No se pudo confirmar de forma estable la fila superior de Log Manager para "
            f"{run.expected_records} registros dentro de {timeout:.0f}s. "
            f"Últimas puntuaciones: {last_scores}. No se continuará con la siguiente cartola."
        )

    def _analyze_latest_log_row(self, run: SapLogRun, frame: np.ndarray):
        scales = (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25, 1.4)
        header = self._locate_template(
            frame,
            self.log_header_template,
            float(self.config.get("dtw_log_header_confidence") or 0.68),
            scales,
        )
        if header is None:
            return {"header": False}, {"header": 0.0}, None

        hx, hy, hw, hh, header_score = header
        scale = hw / float(self.log_header_template.shape[1])
        row_top = hy + hh
        row_height = max(12, int(17 * scale))
        col_defs = {
            "log_id": (0, 82),
            "date": (82, 195),
            "user": (196, 286),
            "company": (286, 360),
            "server": (360, 517),
            "mode": (517, 597),
            "status": (597, 664),
            "total": (664, 722),
            "successful": (722, 760),
        }
        rois: Dict[str, np.ndarray] = {}
        for name, (left, right) in col_defs.items():
            x1 = max(0, hx + int(left * scale))
            x2 = min(frame.shape[1], hx + int(right * scale))
            y1 = max(0, row_top)
            y2 = min(frame.shape[0], row_top + row_height)
            rois[name] = frame[y1:y2, x1:x2]

        static_scores = {
            field: self._match_static_cell(rois[field], self.static_templates_gray[field], scale)
            for field in ("user", "company", "server", "mode", "status")
        }
        expected_number = str(run.expected_records)
        alternatives = tuple(
            str(value)
            for value in (
                run.expected_records - 2,
                run.expected_records - 1,
                run.expected_records + 1,
                run.expected_records + 2,
            )
            if value >= 0 and value != run.expected_records
        )
        total_score = self._match_text(rois["total"], (expected_number,))
        successful_score = self._match_text(rois["successful"], (expected_number,))
        total_alternative = self._match_text(rois["total"], alternatives)
        successful_alternative = self._match_text(rois["successful"], alternatives)
        total_margin = total_score - total_alternative
        successful_margin = successful_score - successful_alternative
        date_score = self._match_text(
            rois["date"], self._date_candidates(run.started_at, datetime.now())
        )
        log_id_signature = self._signature_from_roi(rois["log_id"])
        thresholds = {
            "static": float(self.config.get("dtw_log_static_threshold") or 0.70),
            "number": float(self.config.get("dtw_log_number_threshold") or 0.42),
            "number_margin": float(self.config.get("dtw_log_number_margin_threshold") or 0.02),
            "date": float(self.config.get("dtw_log_date_threshold") or 0.28),
        }
        checks = {field: score >= thresholds["static"] for field, score in static_scores.items()}
        checks["total"] = total_score >= thresholds["number"] and total_margin >= thresholds["number_margin"]
        checks["successful"] = successful_score >= thresholds["number"] and successful_margin >= thresholds["number_margin"]
        checks["date"] = date_score >= thresholds["date"]
        checks["new_log"] = (
            run.baseline_log_id_signature is None
            or log_id_signature != run.baseline_log_id_signature
        )
        scores = {
            "header": round(header_score, 4),
            **{key: round(value, 4) for key, value in static_scores.items()},
            "total": round(total_score, 4),
            "total_alternative": round(total_alternative, 4),
            "total_margin": round(total_margin, 4),
            "successful": round(successful_score, 4),
            "successful_alternative": round(successful_alternative, 4),
            "successful_margin": round(successful_margin, 4),
            "date": round(date_score, 4),
            "new_log": 1.0 if checks["new_log"] else 0.0,
        }
        return checks, scores, log_id_signature

    def _extract_latest_log_id_signature(self, frame: np.ndarray) -> Optional[str]:
        scales = (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25, 1.4)
        header = self._locate_template(
            frame,
            self.log_header_template,
            float(self.config.get("dtw_log_header_confidence") or 0.68),
            scales,
        )
        if header is None:
            raise SapLogManagerVerificationError(
                "No se pudieron reconocer los encabezados de Log Manager para crear la línea base."
            )
        hx, hy, hw, hh, _ = header
        scale = hw / float(self.log_header_template.shape[1])
        row_top = hy + hh
        row_height = max(12, int(17 * scale))
        x1 = max(0, hx)
        x2 = min(frame.shape[1], hx + int(82 * scale))
        y1 = max(0, row_top)
        y2 = min(frame.shape[0], row_top + row_height)
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return None
        return self._signature_from_roi(roi)

    @staticmethod
    def _signature_from_roi(roi: np.ndarray) -> str:
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        edges = cv2.Canny(gray, 40, 140)
        return hashlib.sha256(np.ascontiguousarray(edges).tobytes()).hexdigest()

    @staticmethod
    def _date_candidates(started_at: datetime, now: datetime) -> Tuple[str, ...]:
        start = started_at.replace(second=0, microsecond=0) - timedelta(minutes=1)
        end = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        candidates = []
        cursor = start
        while cursor <= end:
            candidates.append(cursor.strftime("%m-%d-%Y %H:%M"))
            candidates.append(cursor.strftime("%d-%m-%Y %H:%M"))
            cursor += timedelta(minutes=1)
        return tuple(dict.fromkeys(candidates))

    def _match_static_cell(self, roi: np.ndarray, templates: Sequence[np.ndarray], scale: float) -> float:
        if roi.size == 0:
            return 0.0
        best = 0.0
        target_h, target_w = roi.shape[:2]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        for template in templates:
            resized = cv2.resize(
                template,
                (target_w, target_h),
                interpolation=cv2.INTER_AREA if scale <= 1 else cv2.INTER_CUBIC,
            )
            if resized.shape[0] > gray.shape[0] or resized.shape[1] > gray.shape[1]:
                continue
            response = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
            _, score, _, _ = cv2.minMaxLoc(response)
            best = max(best, float(score))
        return best

    def _match_text(self, roi: np.ndarray, candidates: Sequence[str]) -> float:
        if roi.size == 0 or not candidates:
            return 0.0
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        edges = cv2.Canny(gray, 40, 140)
        best = 0.0
        for text in candidates:
            templates = self.text_cache.get(text)
            if templates is None:
                templates = self._render_text_templates(text)
                self.text_cache[text] = templates
            for template in templates:
                for factor in (0.75, 0.85, 0.95, 1.0, 1.1, 1.2):
                    width = max(4, int(template.shape[1] * factor))
                    height = max(4, int(template.shape[0] * factor))
                    if height > edges.shape[0] or width > edges.shape[1]:
                        continue
                    resized = cv2.resize(
                        template,
                        (width, height),
                        interpolation=cv2.INTER_CUBIC if factor > 1 else cv2.INTER_AREA,
                    )
                    match = cv2.matchTemplate(edges, resized, cv2.TM_CCOEFF_NORMED)
                    _, score, _, _ = cv2.minMaxLoc(match)
                    best = max(best, float(score))
        return best

    def _render_text_templates(self, text: str) -> Tuple[np.ndarray, ...]:
        templates = []
        for font_path in self.font_paths:
            for size in (7, 8, 9, 10, 11, 12):
                try:
                    font = ImageFont.truetype(font_path, size * 3)
                    bounds = font.getbbox(text)
                    width = max(8, bounds[2] - bounds[0] + 12)
                    height = max(8, bounds[3] - bounds[1] + 12)
                    image = Image.new("L", (width, height), 255)
                    draw = ImageDraw.Draw(image)
                    draw.text((6 - bounds[0], 6 - bounds[1]), text, font=font, fill=50)
                    resampling = getattr(Image, "Resampling", Image)
                    image = image.resize(
                        (max(5, width // 3), max(5, height // 3)),
                        resampling.LANCZOS,
                    )
                    templates.append(cv2.Canny(np.asarray(image), 40, 140))
                except OSError:
                    continue
        return tuple(templates)

    def _read_ready(self, run: SapLogRun) -> bool:
        try:
            lines = run.ready_path.read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeDecodeError):
            return False
        if len(lines) < 4:
            return False
        try:
            remote_records = int(lines[3].strip())
        except ValueError:
            return False
        return (
            lines[0].strip() == run.run_id
            and lines[1].strip().upper() == run.expected_csv_hash
            and lines[2].strip().upper() == run.expected_csv_hash
            and remote_records == run.expected_records
        )

    @staticmethod
    def _read_marker(path: Path, run_id: str) -> Optional[str]:
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        if not lines or lines[0].strip() != run_id:
            return None
        return " ".join(item.strip() for item in lines[1:] if item.strip()) or "Error no especificado."

    def _capture_frame(self) -> np.ndarray:
        import pyautogui
        shot = pyautogui.screenshot()
        return cv2.cvtColor(np.asarray(shot), cv2.COLOR_RGB2BGR)

    @staticmethod
    def _locate_template(frame: np.ndarray, template: np.ndarray, confidence: float, scales: Sequence[float]):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        best = None
        for scale in scales:
            width = max(8, int(template.shape[1] * scale))
            height = max(8, int(template.shape[0] * scale))
            if width > gray.shape[1] or height > gray.shape[0]:
                continue
            resized = cv2.resize(
                template,
                (width, height),
                interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
            )
            response = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
            _, score, _, location = cv2.minMaxLoc(response)
            candidate = (float(score), int(location[0]), int(location[1]), width, height)
            if best is None or candidate[0] > best[0]:
                best = candidate
        if best is None or best[0] < confidence:
            return None
        return best[1], best[2], best[3], best[4], best[0]

    def _save_capture(self, tag: str) -> None:
        try:
            self._save_frame(self._capture_frame(), tag)
        except Exception as exc:
            self.logger.warning(f"No se pudo guardar captura de diagnóstico: {exc}")

    def _save_frame(self, frame: np.ndarray, tag: str) -> None:
        output = Path(str(self.config.get("output_dir"))) / "rdp-debug"
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{tag}_{int(time.time())}.png"
        if not cv2.imwrite(str(path), frame):
            raise OSError(f"No se pudo guardar la captura: {path}")
        self.logger.info(f"Captura DTW guardada: {path}")

    def cleanup(self, run: SapLogRun) -> None:
        for path in (run.job_path, run.ready_path, run.error_path):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                self.logger.warning(f"No se pudo limpiar archivo OneDrive {path}: {exc}")
