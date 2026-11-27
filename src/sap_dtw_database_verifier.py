from __future__ import annotations

import os
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple

import cv2
import numpy as np


class SapDtwDatabaseVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class SapDtwRun:
    run_id: str
    expected_records: int
    expected_csv_hash: str
    started_at: datetime
    control_dir: Path
    job_path: Path
    ready_path: Path
    go_path: Path
    result_path: Path
    error_path: Path
    baseline_path: Path


class SapDtwDatabaseVerifier:
    def __init__(self, config, logger) -> None:
        self.config = config
        self.logger = logger
        root = Path(str(config.get("root")))
        assets = root / "assets" / "rdp"
        self.export_script_source = assets / "export_dtw_run.vbs"
        self.crash_template_path = assets / "sap_dtw_crash_dialog.png"
        self.desktop_template_path = assets / "carga_data.png"
        missing = [
            str(path)
            for path in (
                self.export_script_source,
                self.crash_template_path,
                self.desktop_template_path,
            )
            if not path.is_file()
        ]
        if missing:
            raise SapDtwDatabaseVerificationError(
                "Faltan archivos para verificar DTW mediante su base de datos: "
                + ", ".join(missing)
            )
        self.crash_template = self._load_gray(self.crash_template_path)
        self.desktop_template = self._load_gray(self.desktop_template_path)
        template_height, template_width = self.crash_template.shape[:2]
        if template_width < 320 or template_height < 180:
            raise SapDtwDatabaseVerificationError(
                "La plantilla del aviso de DTW tiene dimensiones insuficientes."
            )
        self.crash_title_template = self.crash_template[0:30, 0:325].copy()
        self.crash_heading_template = self.crash_template[30:92, 35:290].copy()
        self.crash_button_template = self.crash_template[124:183, 35:320].copy()
        self._last_crash_match_scores = {"title": 0.0, "heading": 0.0, "button": 0.0}
        sync_dir = Path(
            os.path.expandvars(str(config.get("onedrive_local_sync_dir") or "").strip())
        ).expanduser()
        if not sync_dir.is_dir():
            raise SapDtwDatabaseVerificationError(
                f"La carpeta OneDrive local no existe: {sync_dir}"
            )
        control_name = str(config.get("onedrive_control_dir_name") or "scraper-control").strip()
        self.control_dir = sync_dir / control_name
        self.control_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir = self.control_dir / "dtw_log_export_tool"
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.export_script_remote = self.export_dir / "export_dtw_run.vbs"

    @staticmethod
    def _load_gray(path: Path) -> np.ndarray:
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise SapDtwDatabaseVerificationError(f"No se pudo cargar la plantilla: {path}")
        return image

    def prepare_run(self, expected_records: int, expected_csv_hash: str) -> SapDtwRun:
        if expected_records <= 0:
            raise SapDtwDatabaseVerificationError("La cantidad esperada de movimientos debe ser mayor que cero.")
        if len(expected_csv_hash) != 64:
            raise SapDtwDatabaseVerificationError("El SHA-256 de cartola.csv no es válido.")

        export_script_hash, export_script_size = self._publish_export_script()
        run_id = uuid.uuid4().hex
        timestamp = datetime.now()
        paths = {
            "job": self.control_dir / "sap-dtw-job.txt",
            "ready": self.control_dir / f"sap-dtw-ready-{run_id}.txt",
            "go": self.control_dir / f"sap-dtw-go-{run_id}.txt",
            "result": self.control_dir / f"sap-dtw-result-{run_id}.txt",
            "error": self.control_dir / f"sap-dtw-error-{run_id}.txt",
            "baseline": self.control_dir / f"sap-dtw-baseline-{run_id}.txt",
        }
        for key in ("ready", "go", "result", "error", "baseline"):
            paths[key].unlink(missing_ok=True)

        company_db = str(self.config.get("dtw_company_db") or "").strip()
        server = str(self.config.get("dtw_server") or "").strip()
        username = str(self.config.get("dtw_sap_user") or "manager").strip()
        mdb_path = str(self.config.get("dtw_mdb_path") or "").strip()
        dtw_exe = str(self.config.get("dtw_exe_path") or "").strip()
        xml_path = str(self.config.get("dtw_xml_path") or "").strip()
        if not all((company_db, server, username, mdb_path, dtw_exe, xml_path)):
            raise SapDtwDatabaseVerificationError(
                "Falta DTW_COMPANY_DB, DTW_SERVER, DTW_SAP_USER, DTW_MDB_PATH, "
                "DTW_EXE_PATH o DTW_XML_PATH en .env."
            )

        manifest_lines = (
            run_id,
            expected_csv_hash.upper(),
            str(expected_records),
            company_db,
            server,
            username,
            mdb_path,
            dtw_exe,
            xml_path,
            export_script_hash,
            str(export_script_size),
        )
        temporary = self.control_dir / f"sap-dtw-job-{run_id}.tmp"
        try:
            temporary.write_text("\n".join(manifest_lines) + "\n", encoding="ascii", newline="\n")
            os.replace(temporary, paths["job"])
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise SapDtwDatabaseVerificationError(
                f"No se pudo publicar el manifiesto de DTW en OneDrive: {exc}"
            ) from exc

        return SapDtwRun(
            run_id=run_id,
            expected_records=expected_records,
            expected_csv_hash=expected_csv_hash.upper(),
            started_at=timestamp,
            control_dir=self.control_dir,
            job_path=paths["job"],
            ready_path=paths["ready"],
            go_path=paths["go"],
            result_path=paths["result"],
            error_path=paths["error"],
            baseline_path=paths["baseline"],
        )

    def wait_for_completion(self, run: SapDtwRun, activate_rdp=None) -> Dict[str, object]:
        timeout = float(self.config.get("dtw_import_wait_timeout", 900) or 900)
        sync_timeout = float(self.config.get("onedrive_sync_timeout", 300) or 300)
        poll = max(0.15, float(self.config.get("rdp_visual_poll_seconds", 0.25) or 0.25))
        self.logger.info(
            "Verificación DTW por base de datos: se capturará el LogID anterior, "
            "se ejecutará la importación y se consultará OLOG/LOG1 después del cierre de DTW."
        )
        baseline = self._wait_for_ready(run, sync_timeout)
        baseline_id = baseline["BASELINE_LOG_ID"]
        self.logger.info(
            f"Línea base DTW confirmada: último LogID={baseline_id}. "
            "Se autoriza ahora el inicio de la importación."
        )
        self._write_atomic(run.go_path, run.run_id + "\n")
        self.logger.info(
            "Señal de inicio enviada por OneDrive. Esperando el cierre de DTW y su registro OLOG."
        )
        if activate_rdp is not None:
            activate_rdp()
        crash_seen = self._wait_for_result(run, timeout, poll)
        result = self._parse_key_values(run.result_path)
        return self._validate_result(run, baseline_id, result, crash_seen)

    def dismiss_stale_crash_dialog(self, activate_rdp=None) -> bool:
        try:
            import pyautogui
        except ImportError as exc:
            raise SapDtwDatabaseVerificationError("PyAutoGUI no está instalado.") from exc

        if activate_rdp is not None:
            activate_rdp()
        time.sleep(0.25)
        confidence = float(self.config.get("rdp_visual_crash_confidence", 0.72) or 0.72)
        scales = (0.65, 0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.3, 1.5, 1.75, 2.0)
        frame = self._capture_frame()
        match = self._locate_crash_dialog(frame, scales, confidence)
        if match is None:
            scores = self._last_crash_match_scores
            self.logger.info(
                "Preflight RDP: no se detectó un aviso residual de DTW; "
                f"coincidencias title={scores['title']:.3f}, "
                f"heading={scores['heading']:.3f}, button={scores['button']:.3f}."
            )
            return False

        self._save_frame(frame, None, "sap_dtw_stale_crash_dialog_before_close")
        self.logger.warning(
            "Preflight RDP: se detectó un aviso de cierre inesperado de una ejecución anterior de DTW. "
            "Se cerrará antes de intentar iniciar una nueva cartola."
        )
        if activate_rdp is not None:
            activate_rdp()
        self._dismiss_crash_dialog(pyautogui, match, scales, confidence)
        time.sleep(0.5)
        if activate_rdp is not None:
            activate_rdp()
        frame_after = self._capture_frame()
        if self._locate_crash_dialog(frame_after, scales, confidence) is not None:
            self._save_frame(frame_after, None, "sap_dtw_stale_crash_dialog_still_visible")
            raise SapDtwDatabaseVerificationError(
                "El aviso residual de DTW no desapareció. No se iniciará una nueva importación."
            )
        self.logger.info(
            "Preflight RDP: aviso residual cerrado y desaparición confirmada. "
            "El BAT comprobará que no queden procesos DTW.exe antes de importar."
        )
        return True

    def _publish_export_script(self) -> Tuple[str, int]:
        temporary = self.export_script_remote.with_suffix(".vbs.tmp")
        try:
            shutil.copyfile(self.export_script_source, temporary)
            os.replace(temporary, self.export_script_remote)
            payload = self.export_script_remote.read_bytes()
            digest = __import__("hashlib").sha256(payload).hexdigest().upper()
            return digest, len(payload)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise SapDtwDatabaseVerificationError(
                f"No se pudo publicar el exportador DTW en OneDrive: {exc}"
            ) from exc

    def _wait_for_ready(self, run: SapDtwRun, timeout: float) -> Dict[str, str]:
        deadline = time.monotonic() + timeout
        last_log = 0.0
        while time.monotonic() < deadline:
            error = self._read_error(run.error_path, run.run_id)
            if error:
                raise SapDtwDatabaseVerificationError(
                    "El BAT remoto no pudo preparar la importación: " + error
                )
            if run.ready_path.is_file():
                ready = self._parse_key_values(run.ready_path)
                if ready.get("RUN_ID") != run.run_id:
                    time.sleep(0.25)
                    continue
                if ready.get("CSV_HASH", "").upper() != run.expected_csv_hash:
                    raise SapDtwDatabaseVerificationError(
                        "El BAT remoto confirmó un SHA-256 distinto del manifiesto."
                    )
                if ready.get("REMOTE_HASH", "").upper() != run.expected_csv_hash:
                    raise SapDtwDatabaseVerificationError(
                        "El SHA-256 remoto de cartola.csv no coincide con el archivo local."
                    )
                if not ready.get("BASELINE_LOG_ID", "").strip().isdigit():
                    raise SapDtwDatabaseVerificationError(
                        "El BAT no entregó un BASELINE_LOG_ID válido."
                    )
                return ready
            now = time.monotonic()
            if now - last_log >= 10:
                self.logger.info("Esperando confirmación de OneDrive y línea base OLOG del equipo SAP.")
                last_log = now
            time.sleep(0.5)
        raise SapDtwDatabaseVerificationError(
            f"No se recibió la línea base OLOG del equipo SAP en {timeout:.0f}s."
        )

    def _wait_for_result(self, run: SapDtwRun, timeout: float, poll: float) -> bool:
        try:
            import pyautogui
        except ImportError as exc:
            raise SapDtwDatabaseVerificationError("PyAutoGUI no está instalado.") from exc

        deadline = time.monotonic() + timeout
        last_log = 0.0
        crash_seen = False
        crash_confidence = float(self.config.get("rdp_visual_crash_confidence", 0.72) or 0.72)
        scales = (0.65, 0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.3, 1.5, 1.75, 2.0)
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            crash_match = self._locate_crash_dialog(frame, scales, crash_confidence)
            if crash_match is not None:
                self._save_frame(frame, run, "sap_dtw_crash_dialog_before_close")
                self._dismiss_crash_dialog(pyautogui, crash_match, scales, crash_confidence)
                crash_seen = True
                self.logger.warning(
                    "Se detectó el aviso de cierre inesperado de DTW. "
                    "Se guardó la captura y se cerró el aviso para permitir que el BAT exporte OLOG."
                )
                time.sleep(0.6)
                continue

            error = self._read_error(run.error_path, run.run_id)
            if error:
                raise SapDtwDatabaseVerificationError(
                    "El BAT remoto informó un error después de la ejecución: " + error
                )
            if run.result_path.is_file():
                result = self._parse_key_values(run.result_path)
                if result.get("RUN_ID") == run.run_id:
                    watch_seconds = max(
                        3.0,
                        float(self.config.get("dtw_crash_dialog_watch_seconds", 20) or 20),
                    )
                    self.logger.info(
                        f"Resultado OLOG/LOG1 recibido. Se vigilará el aviso tardío de cierre de DTW "
                        f"durante {watch_seconds:.0f}s antes de continuar."
                    )
                    settle_until = time.monotonic() + watch_seconds
                    last_watch_log = 0.0
                    while time.monotonic() < settle_until:
                        settle_frame = self._capture_frame()
                        late_crash = self._locate_crash_dialog(
                            settle_frame,
                            scales,
                            crash_confidence,
                        )
                        if late_crash is not None:
                            self._save_frame(settle_frame, run, "sap_dtw_crash_dialog_after_export")
                            self._dismiss_crash_dialog(pyautogui, late_crash, scales, crash_confidence)
                            crash_seen = True
                            self.logger.warning(
                                "Se detectó y cerró el aviso tardío de DTW después de recibir OLOG/LOG1."
                            )
                            settle_until = time.monotonic() + 2.0
                        now_watch = time.monotonic()
                        if now_watch - last_watch_log >= 5.0:
                            self.logger.info(
                                "Vigilando cierre tardío de DTW; "
                                f"aviso detectado={'sí' if crash_seen else 'no'}."
                            )
                            last_watch_log = now_watch
                        time.sleep(0.25)
                    self.logger.info("Resultado OLOG/LOG1 recibido desde el equipo SAP mediante OneDrive.")
                    return crash_seen
            now = time.monotonic()
            if now - last_log >= 10:
                scores = self._last_crash_match_scores
                self.logger.info(
                    "Esperando el resultado OLOG/LOG1 de DTW; "
                    f"aviso de cierre detectado={'sí' if crash_seen else 'no'}; "
                    f"coincidencias title={scores['title']:.3f}, "
                    f"heading={scores['heading']:.3f}, button={scores['button']:.3f}."
                )
                last_log = now
            time.sleep(poll)
        self._save_frame(self._capture_frame(), run, "sap_dtw_database_result_timeout")
        raise SapDtwDatabaseVerificationError(
            f"DTW no publicó el resultado OLOG/LOG1 dentro de {timeout:.0f}s. "
            "La importación queda sin confirmar y no se procesarán otras cartolas."
        )

    @staticmethod
    def _match_at_scale(gray: np.ndarray, template: np.ndarray, scale: float):
        width = max(8, int(template.shape[1] * scale))
        height = max(8, int(template.shape[0] * scale))
        if width > gray.shape[1] or height > gray.shape[0]:
            return None
        resized = cv2.resize(
            template,
            (width, height),
            interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
        )
        response = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
        _, score, _, location = cv2.minMaxLoc(response)
        return float(score), int(location[0]), int(location[1]), width, height

    def _locate_crash_dialog(
        self,
        frame: np.ndarray,
        scales: Sequence[float],
        confidence: float,
    ):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        best_scores = {"title": 0.0, "heading": 0.0, "button": 0.0}
        for scale in scales:
            title = self._match_at_scale(gray, self.crash_title_template, scale)
            heading = self._match_at_scale(gray, self.crash_heading_template, scale)
            button = self._match_at_scale(gray, self.crash_button_template, scale)
            if title is None or heading is None or button is None:
                continue
            title_score, title_x, title_y, _, _ = title
            heading_score, heading_x, heading_y, _, _ = heading
            button_score, button_x, button_y, button_w, button_h = button
            best_scores["title"] = max(best_scores["title"], title_score)
            best_scores["heading"] = max(best_scores["heading"], heading_score)
            best_scores["button"] = max(best_scores["button"], button_score)
            anchor_threshold = max(0.50, confidence - 0.12)
            if min(title_score, heading_score, button_score) < anchor_threshold:
                continue
            origins = (
                (title_x, title_y),
                (heading_x - int(35 * scale), heading_y - int(30 * scale)),
                (button_x - int(35 * scale), button_y - int(124 * scale)),
            )
            origin_x = int(round(sum(point[0] for point in origins) / 3))
            origin_y = int(round(sum(point[1] for point in origins) / 3))
            tolerance = max(10, int(16 * scale))
            if any(
                abs(point[0] - origin_x) > tolerance
                or abs(point[1] - origin_y) > tolerance
                for point in origins
            ):
                continue
            dialog_w = int(self.crash_template.shape[1] * scale)
            dialog_h = int(self.crash_template.shape[0] * scale)
            score = min(title_score, heading_score, button_score)
            self._last_crash_match_scores = best_scores
            return (
                origin_x,
                origin_y,
                dialog_w,
                dialog_h,
                score,
                button_x,
                button_y,
                button_w,
                button_h,
            )
        self._last_crash_match_scores = best_scores
        fallback = self._locate_template(frame, self.crash_template, confidence, scales)
        if fallback is not None:
            x, y, width, height, score = fallback
            button_x = x + int(35 * width / self.crash_template.shape[1])
            button_y = y + int(124 * height / self.crash_template.shape[0])
            button_w = int(self.crash_button_template.shape[1] * width / self.crash_template.shape[1])
            button_h = int(self.crash_button_template.shape[0] * height / self.crash_template.shape[0])
            return (x, y, width, height, score, button_x, button_y, button_w, button_h)
        return None

    def _dismiss_crash_dialog(self, pyautogui, match, scales: Sequence[float], confidence: float) -> None:
        _, _, _, _, score, button_x, button_y, button_w, button_h = match

        # El aviso de Windows deja seleccionado por defecto "Cerrar el programa".
        # Enter evita depender de que el botón conserve exactamente la misma posición.
        pyautogui.press("enter")
        deadline = time.monotonic() + 2.0
        frame = self._capture_frame()
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            if self._locate_crash_dialog(frame, scales, confidence) is None:
                self.logger.info(
                    f"El aviso residual de DTW se cerró con Enter (coincidencia visual={score:.3f})."
                )
                return
            time.sleep(0.25)

        # Si Enter no actuó sobre el aviso, usar el botón detectado visualmente.
        self._save_frame(frame, None, "sap_dtw_crash_dialog_enter_not_closed")
        close_x = button_x + button_w // 2
        close_y = button_y + button_h // 2
        pyautogui.click(close_x, close_y)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            if self._locate_crash_dialog(frame, scales, confidence) is None:
                self.logger.info(
                    "El aviso de cierre de DTW se cerró al pulsar el botón reconocido después del intento con Enter."
                )
                return
            time.sleep(0.25)

        self._save_frame(frame, None, "sap_dtw_crash_dialog_not_closed")
        pyautogui.press("enter")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            frame = self._capture_frame()
            if self._locate_crash_dialog(frame, scales, confidence) is None:
                self.logger.info("El aviso de cierre de DTW desapareció después del segundo intento con Enter.")
                return
            time.sleep(0.25)
        self._save_frame(frame, None, "sap_dtw_crash_dialog_not_closed_after_enter")
        raise SapDtwDatabaseVerificationError(
            "Se reconoció el aviso de cierre inesperado de DTW, pero no desapareció después de Enter ni del clic en 'Cerrar el programa'."
        )

    def _validate_result(
        self,
        run: SapDtwRun,
        baseline_id_text: str,
        data: Dict[str, str],
        crash_seen: bool,
    ) -> Dict[str, object]:
        if data.get("RUN_ID") != run.run_id:
            raise SapDtwDatabaseVerificationError("El resultado DTW pertenece a otra ejecución.")
        if data.get("STATE") != "RESULT_READY":
            state = str(data.get("STATE", "sin estado"))
            diagnostic_remote = str(data.get("DIAGNOSTIC_OLOG_PATH", "")).strip()
            diagnostic_name = Path(diagnostic_remote).name if diagnostic_remote else ""
            diagnostic_local = run.control_dir / diagnostic_name if diagnostic_name else None
            detail = f"DTW no generó un resultado de importación válido: {state}."
            if diagnostic_local is not None:
                detail += f" Últimos registros OLOG exportados: {diagnostic_local}"
            expected = []
            for key in ("EXPECTED_USER", "EXPECTED_COMPANY", "EXPECTED_SERVER"):
                value = str(data.get(key, "")).strip()
                if value:
                    expected.append(f"{key}={value}")
            if expected:
                detail += " Filtros usados: " + ", ".join(expected) + "."
            raise SapDtwDatabaseVerificationError(detail)

        def number(key: str) -> int:
            value = data.get(key, "").strip()
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise SapDtwDatabaseVerificationError(
                    f"El campo {key} del resultado DTW no es un entero válido: {value!r}."
                ) from exc

        baseline_id = int(baseline_id_text)
        log_id = number("LOG_ID")
        if log_id <= baseline_id:
            raise SapDtwDatabaseVerificationError(
                f"El LogID {log_id} no es posterior a la línea base {baseline_id}."
            )

        expected_company = str(self.config.get("dtw_company_db") or "").strip()
        expected_server = str(self.config.get("dtw_server") or "").strip()
        expected_user = str(self.config.get("dtw_sap_user") or "manager").strip()
        for key, expected in (
            ("COMPANY", expected_company),
            ("SERVER", expected_server),
            ("USERNAME", expected_user),
        ):
            actual = data.get(key, "").strip()
            if actual.casefold() != expected.casefold():
                raise SapDtwDatabaseVerificationError(
                    f"El nuevo LogID {log_id} pertenece a {key}={actual!r}, "
                    f"pero se esperaba {expected!r}."
                )

        mode = data.get("CUMMODE", "").strip()
        if mode != "1":
            raise SapDtwDatabaseVerificationError(
                f"DTW registró CUMMode={mode!r}; se esperaba Create (CUMMode=1)."
            )

        total = number("TOTAL_RECORD")
        add_success = number("ADD_SUCCESS")
        add_failed = number("ADD_FAILED")
        update_success = number("UPDATE_SUCCESS")
        update_failed = number("UPDATE_FAILED")
        detail_count = number("DETAIL_COUNT")
        detail_success = number("DETAIL_SUCCESS")
        detail_failed = number("DETAIL_FAILED")
        successful = add_success + update_success
        failed = add_failed + update_failed

        if total <= 0:
            raise SapDtwDatabaseVerificationError("OLOG registró TotalRecord=0; no se confirma la importación.")
        if failed != 0:
            raise SapDtwDatabaseVerificationError(
                f"DTW registró {failed} registro(s) fallido(s): AddFaiCnt={add_failed}, UpdFaiCnt={update_failed}."
            )
        if successful != total:
            raise SapDtwDatabaseVerificationError(
                f"Los contadores OLOG no cuadran: exitosos={successful}, TotalRecord={total}."
            )
        if data.get("DEL_FLAG", "").strip().casefold() not in {"false", "falso", "0", "no"}:
            raise SapDtwDatabaseVerificationError(
                f"El registro OLOG tiene DelFlag={data.get('DEL_FLAG')!r}; no se considera válido."
            )
        if data.get("ERROR_FILE_PATH", "").strip():
            raise SapDtwDatabaseVerificationError(
                "OLOG contiene ErrorFilePath; la ejecución generó un archivo de registros fallidos."
            )
        if data.get("DETAIL_QUERY_OK", "").strip().casefold() not in {"true", "verdadero", "1", "-1"}:
            raise SapDtwDatabaseVerificationError(
                "No se pudieron consultar los detalles de LOG1 para el LogID nuevo: "
                + data.get("DETAIL_QUERY_ERROR", "sin detalle del proveedor Access")
            )
        if detail_count != total:
            raise SapDtwDatabaseVerificationError(
                f"LOG1 contiene {detail_count} detalle(s), pero OLOG registra {total} movimiento(s)."
            )
        if detail_failed != 0 or detail_success != total:
            raise SapDtwDatabaseVerificationError(
                f"LOG1 no confirma todos los detalles: exitosos={detail_success}, fallidos={detail_failed}, total={detail_count}."
            )

        expected_source = run.expected_records
        if expected_source != total:
            self.logger.warning(
                f"La cartola contiene {expected_source} movimiento(s), mientras DTW registró "
                f"{total} registro(s) en OLOG. No se comparan como unidades equivalentes: "
                "se verifica la consistencia interna de OLOG y LOG1."
            )

        result = {
            "processed": total,
            "total": total,
            "successful_records": successful,
            "failed_records": failed,
            "errors_detected": failed,
            "state": "SUCCEEDED",
            "verification_method": "DTW_MDB_OLOG_LOG1",
            "log_id": str(data.get("LOG_ID", "")),
            "baseline_log_id": baseline_id_text,
            "company_db": data.get("COMPANY"),
            "server": data.get("SERVER"),
            "username": data.get("USERNAME"),
            "datetime": data.get("DATETIME"),
            "mode": data.get("CUMMODE"),
            "detail_count": detail_count,
            "detail_success": detail_success,
            "detail_failed": detail_failed,
            "error_file_path": data.get("ERROR_FILE_PATH", ""),
            "crash_dialog_detected": crash_seen,
            "dtw_exit_code": data.get("DTW_EXIT_CODE", ""),
            "duration_seconds": round((datetime.now() - run.started_at).total_seconds(), 2),
        }
        self.logger.info(
            f"Importación DTW confirmada desde dtw.mdb: LogID={result['log_id']}, "
            f"TotalRecord={total}, exitosos={successful}, fallidos={failed}, "
            f"LOG1={detail_count}/{total}."
        )
        return result

    def _capture_frame(self) -> np.ndarray:
        import pyautogui
        screenshot = pyautogui.screenshot()
        return cv2.cvtColor(np.asarray(screenshot), cv2.COLOR_RGB2BGR)

    @staticmethod
    def _locate_template(
        frame: np.ndarray,
        template: np.ndarray,
        confidence: float,
        scales: Sequence[float],
    ) -> Optional[Tuple[int, int, int, int, float]]:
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

    def _save_frame(self, frame: np.ndarray, run: Optional[SapDtwRun], tag: str) -> None:
        output = Path(str(self.config.get("output_dir"))) / "rdp-debug"
        output.mkdir(parents=True, exist_ok=True)
        suffix = run.run_id if run is not None else str(int(time.time()))
        path = output / f"{tag}_{suffix}.png"
        if not cv2.imwrite(str(path), frame):
            raise OSError(f"No se pudo guardar la captura: {path}")
        self.logger.info(f"Captura DTW guardada: {path}")

    @staticmethod
    def _parse_key_values(path: Path) -> Dict[str, str]:
        content = path.read_text(encoding="cp1252", errors="replace")
        data: Dict[str, str] = {}
        for line in content.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            data[key.strip().upper()] = value.strip()
        return data

    @staticmethod
    def _read_error(path: Path, run_id: str) -> Optional[str]:
        try:
            data = SapDtwDatabaseVerifier._parse_key_values(path)
        except OSError:
            return None
        if data.get("RUN_ID") != run_id:
            return None
        return data.get("ERROR") or None

    @staticmethod
    def _write_atomic(path: Path, value: str) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(value, encoding="ascii", newline="\n")
        os.replace(temporary, path)

    def cleanup(self, run: SapDtwRun) -> None:
        for path in (run.job_path, run.ready_path, run.go_path, run.baseline_path):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                self.logger.warning(f"No se pudo limpiar el archivo de control OneDrive {path}: {exc}")
