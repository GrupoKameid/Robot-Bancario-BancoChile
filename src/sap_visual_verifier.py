from __future__ import annotations

import hashlib
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


class SapVisualVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class SapVisualRun:
    run_id: str
    expected_records: int
    expected_csv_hash: str
    job_path: Path
    ready_path: Path
    error_path: Path


class SapVisualImportVerifier:
    def __init__(self, config, logger) -> None:
        self.config = config
        self.logger = logger
        root = Path(str(config.get("root")))
        assets = root / "assets" / "rdp"
        self.progress_template_path = assets / "sap_progress_title.png"
        self.crash_template_path = assets / "sap_dtw_crash_dialog.png"
        self.zero_template_path = assets / "sap_zero_digit.png"
        self.bat_template_path = assets / "CARGA_DATA_visual.bat"
        required = (
            self.progress_template_path,
            self.crash_template_path,
            self.zero_template_path,
            self.bat_template_path,
        )
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise SapVisualVerificationError(
                "Faltan recursos de verificación visual: " + ", ".join(missing)
            )
        self.progress_template = cv2.imread(
            str(self.progress_template_path), cv2.IMREAD_GRAYSCALE
        )
        self.crash_template = cv2.imread(
            str(self.crash_template_path), cv2.IMREAD_GRAYSCALE
        )
        self.zero_template = cv2.imread(
            str(self.zero_template_path), cv2.IMREAD_GRAYSCALE
        )
        if any(item is None for item in (
            self.progress_template,
            self.crash_template,
            self.zero_template,
        )):
            raise SapVisualVerificationError(
                "No se pudieron cargar las plantillas visuales de DTW."
            )
        self.font_paths = self._font_paths()
        self._text_template_cache: Dict[str, Tuple[np.ndarray, ...]] = {}
        if not self.font_paths:
            raise SapVisualVerificationError(
                "No se encontraron fuentes del sistema para comparar los contadores visuales de DTW."
            )

    @staticmethod
    def _font_paths() -> Tuple[str, ...]:
        windir = os.environ.get("WINDIR", r"C:\Windows")
        fonts = Path(windir) / "Fonts"
        candidates = (
            "micross.ttf",
            "arial.ttf",
            "arialbd.ttf",
            "tahoma.ttf",
            "tahomabd.ttf",
            "segoeui.ttf",
            "segoeuib.ttf",
        )
        return tuple(str(fonts / name) for name in candidates if (fonts / name).is_file())

    def prepare_run(self, expected_records: int, expected_csv_hash: str) -> SapVisualRun:
        if expected_records <= 0:
            raise SapVisualVerificationError(
                "La cantidad esperada de movimientos debe ser mayor que cero."
            )
        if len(expected_csv_hash) != 64:
            raise SapVisualVerificationError("El SHA-256 de cartola.csv no es válido.")

        sync_dir = Path(str(self.config.get("onedrive_local_sync_dir"))).expanduser().resolve()
        control_name = str(
            self.config.get("onedrive_control_dir_name") or "scraper-control"
        ).strip()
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
            raise SapVisualVerificationError(
                f"No se pudo publicar el manifiesto de importación en OneDrive: {exc}"
            ) from exc

        return SapVisualRun(
            run_id=run_id,
            expected_records=expected_records,
            expected_csv_hash=expected_csv_hash.upper(),
            job_path=job_path,
            ready_path=ready_path,
            error_path=error_path,
        )

    def wait_for_completion(self, run: SapVisualRun) -> Dict[str, object]:
        try:
            import pyautogui
        except ImportError as exc:
            raise SapVisualVerificationError(
                "PyAutoGUI no está instalado para capturar la sesión RDP."
            ) from exc

        start_timeout = float(self.config.get("rdp_visual_start_timeout") or 360)
        import_timeout = float(self.config.get("rdp_visual_import_timeout") or 1800)
        poll_seconds = max(0.12, float(self.config.get("rdp_visual_poll_seconds") or 0.25))
        post_close_wait = float(self.config.get("rdp_visual_post_close_wait") or 20)
        deadline = time.monotonic() + start_timeout + import_timeout + post_close_wait + 10
        started_at = time.monotonic()
        ready = False
        progress_seen = False
        complete_samples = 0
        success_seen = False
        progress_missing_at: Optional[float] = None
        last_progress_log = 0.0
        last_scores: Dict[str, float] = {}

        self.logger.info(
            "Supervisión visual de DTW iniciada con OpenCV; no se utiliza OCR, "
            "PowerShell remoto ni UI Automation."
        )

        while time.monotonic() < deadline:
            error = self._read_marker(run.error_path, run.run_id)
            if error is not None:
                self._save_capture("sap_visual_transfer_error")
                raise SapVisualVerificationError(
                    "CARGA DATA no pudo validar cartola.csv en el equipo SAP: " + error
                )

            receipt = self._read_ready(run)
            if receipt and not ready:
                ready = True
                self.logger.info(
                    "CARGA DATA confirmó por OneDrive el SHA-256 remoto de cartola.csv."
                )

            try:
                frame = self._capture_frame()
            except Exception as exc:
                raise SapVisualVerificationError(
                    f"No se pudo capturar la sesión RDP para verificar DTW: {exc}"
                ) from exc

            crash_match = self._locate_template(
                frame,
                self.crash_template,
                float(self.config.get("rdp_visual_crash_confidence") or 0.72),
                (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25),
            )
            if crash_match is not None:
                self._save_frame(frame, "sap_dtw_crash_dialog")
                dismissed = self._dismiss_crash_dialog(crash_match)
                if success_seen and ready and dismissed:
                    self.logger.warning(
                        "DTW mostró el cuadro 'dejó de funcionar' después de que OpenCV "
                        "confirmara 100%, el total esperado y cero errores. El cuadro se cerró."
                    )
                    return self._success_result(
                        run,
                        "COMPLETADO_VISUAL_CON_CIERRE_DTW",
                        last_scores,
                        crash_dialog_detected=True,
                        started_at=started_at,
                    )
                if not dismissed:
                    raise SapVisualVerificationError(
                        "Se detectó el cuadro de cierre inesperado de DTW, pero no se pudo "
                        "cerrar visualmente. No se continuará con la siguiente cartola."
                    )
                raise SapVisualVerificationError(
                    "DTW se cerró con el mensaje 'Data Transfer Workbench dejó de funcionar' "
                    "antes de que OpenCV confirmara 100%, todos los movimientos y cero errores. "
                    "La cartola no se marcará como completada."
                )

            progress_match = self._locate_template(
                frame,
                self.progress_template,
                float(self.config.get("rdp_visual_progress_confidence") or 0.72),
                (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25),
            )

            if progress_match is not None:
                progress_seen = True
                progress_missing_at = None
                metrics = self._inspect_progress(frame, progress_match, run.expected_records)
                last_scores = metrics
                criteria = bool(metrics.get("complete_confirmed"))
                if ready and criteria:
                    complete_samples += 1
                    if complete_samples >= 2 and not success_seen:
                        success_seen = True
                        self._save_frame(frame, "sap_dtw_visual_100_percent")
                        self.logger.info(
                            "OpenCV confirmó visualmente 100%, cero errores y "
                            f"{run.expected_records} de {run.expected_records} movimientos."
                        )
                else:
                    complete_samples = 0

                now = time.monotonic()
                if now - last_progress_log >= 2.0:
                    self.logger.info(
                        "DTW Progress detectado; coincidencias visuales: "
                        f"100%={metrics.get('percent_100', 0.0):.3f}, "
                        f"errores=0:{metrics.get('errors_zero', 0.0):.3f}, "
                        f"contador esperado={metrics.get('counter_expected', 0.0):.3f}."
                    )
                    last_progress_log = now

            elif progress_seen:
                if progress_missing_at is None:
                    progress_missing_at = time.monotonic()
                    self.logger.info(
                        "La ventana Progress desapareció; esperando el cierre automático de DTW "
                        "y el posible cuadro de error posterior."
                    )
                if success_seen and ready:
                    elapsed = time.monotonic() - progress_missing_at
                    if elapsed >= post_close_wait:
                        self._save_frame(frame, "sap_dtw_closed_without_expected_dialog")
                        raise SapVisualVerificationError(
                            "Progress desapareció después de completar visualmente los "
                            "contadores, pero no apareció el cuadro de cierre esperado de DTW "
                            "ni otra señal visual inequívoca. Resultado no confirmado; "
                            "no se procesará la siguiente cartola."
                        )
                elif time.monotonic() - progress_missing_at >= 3.0:
                    self._save_frame(frame, "sap_dtw_progress_closed_without_success")
                    raise SapVisualVerificationError(
                        "DTW cerró la ventana Progress antes de que OpenCV pudiera confirmar "
                        "100%, el contador esperado y cero errores."
                    )
            else:
                elapsed = time.monotonic() - started_at
                if elapsed >= start_timeout:
                    self._save_frame(frame, "sap_dtw_progress_not_detected")
                    raise SapVisualVerificationError(
                        "No se detectó visualmente la ventana Progress de DTW dentro del plazo. "
                        "Comprueba que el acceso directo CARGA DATA ejecute el BAT visual actualizado."
                    )

            time.sleep(poll_seconds)

        self._save_capture("sap_dtw_visual_timeout")
        if not ready:
            raise SapVisualVerificationError(
                "No se recibió la confirmación de CARGA DATA desde OneDrive. "
                "Comprueba que el BAT visual esté instalado en el acceso directo remoto."
            )
        if not progress_seen:
            raise SapVisualVerificationError(
                "Se agotó el tiempo sin detectar Progress de DTW."
            )
        raise SapVisualVerificationError(
            "Se agotó el tiempo de supervisión visual de DTW. "
            f"Últimas coincidencias: {last_scores}. No se procesará la siguiente cartola."
        )

    def _dismiss_crash_dialog(
        self,
        match: Tuple[int, int, int, int, float],
    ) -> bool:
        import pyautogui

        x, y, width, height, _ = match
        button_x = x + int(width * 0.55)
        button_y = y + int(height * 0.70)
        pyautogui.click(button_x, button_y)
        end = time.monotonic() + 8.0
        confidence = float(self.config.get("rdp_visual_crash_confidence") or 0.72)
        scales = (0.75, 0.85, 0.95, 1.0, 1.05, 1.15, 1.25)

        while time.monotonic() < end:
            time.sleep(0.25)
            frame = self._capture_frame()
            if self._locate_template(frame, self.crash_template, confidence, scales) is None:
                self.logger.info(
                    "El cuadro 'Data Transfer Workbench dejó de funcionar' se cerró."
                )
                return True

        pyautogui.press("enter")
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            time.sleep(0.25)
            frame = self._capture_frame()
            if self._locate_template(frame, self.crash_template, confidence, scales) is None:
                self.logger.info(
                    "El cuadro de cierre de DTW se cerró después de pulsar Enter."
                )
                return True

        self._save_capture("sap_dtw_crash_dialog_not_dismissed")
        return False

    def _capture_frame(self) -> np.ndarray:
        import pyautogui

        screenshot = pyautogui.screenshot()
        rgb = np.asarray(screenshot)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    @staticmethod
    def _locate_template(
        frame: np.ndarray,
        template: np.ndarray,
        confidence: float,
        scales: Tuple[float, ...],
    ) -> Optional[Tuple[int, int, int, int, float]]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        best = None
        for scale in scales:
            width = int(template.shape[1] * scale)
            height = int(template.shape[0] * scale)
            if width < 8 or height < 8 or width > gray.shape[1] or height > gray.shape[0]:
                continue
            resized = cv2.resize(
                template,
                (width, height),
                interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
            )
            match = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
            _, score, _, location = cv2.minMaxLoc(match)
            candidate = (float(score), int(location[0]), int(location[1]), width, height)
            if best is None or candidate[0] > best[0]:
                best = candidate
        if best is None or best[0] < confidence:
            return None
        return best[1], best[2], best[3], best[4], best[0]

    def _inspect_progress(
        self,
        frame: np.ndarray,
        match: Tuple[int, int, int, int, float],
        expected_records: int,
    ) -> Dict[str, float]:
        x, y, width, _, _ = match
        scale = width / float(self.progress_template.shape[1])
        window_width = int(350 * scale)
        window_height = int(253 * scale)
        x2 = min(frame.shape[1], x + window_width)
        y2 = min(frame.shape[0], y + window_height)
        window = frame[max(0, y):y2, max(0, x):x2]
        percent_roi = self._relative_roi(window, (220, 94, 335, 128), scale)
        errors_roi = self._relative_roi(window, (232, 115, 260, 136), scale)
        counter_roi = self._relative_roi(window, (218, 137, 345, 166), scale)

        percent_score = self._match_rendered_text(percent_roi, "100%")
        percent_alternatives = max(
            self._match_rendered_text(percent_roi, candidate)
            for candidate in ("99%", "98%", "97%")
        )
        counter_text = f"{expected_records} out of {expected_records}"
        counter_score = self._match_rendered_text(counter_roi, counter_text)
        counter_alternatives = max(
            self._match_rendered_text(counter_roi, candidate)
            for candidate in (
                f"{max(0, expected_records - 1)} out of {expected_records}",
                f"{expected_records} out of {expected_records + 1}",
                f"{max(0, expected_records - 2)} out of {expected_records}",
            )
        )
        zero_score = self._match_zero(errors_roi)
        percent_margin = percent_score - percent_alternatives
        counter_margin = counter_score - counter_alternatives
        thresholds = {
            "percent_100": percent_score,
            "percent_alternative": percent_alternatives,
            "percent_margin": percent_margin,
            "errors_zero": zero_score,
            "counter_expected": counter_score,
            "counter_alternative": counter_alternatives,
            "counter_margin": counter_margin,
        }
        thresholds["complete_confirmed"] = float(
            percent_score >= float(self.config.get("rdp_visual_percent_threshold") or 0.64)
            and percent_margin >= float(self.config.get("rdp_visual_text_margin") or 0.05)
            and zero_score >= float(self.config.get("rdp_visual_zero_threshold") or 0.82)
            and counter_score >= float(self.config.get("rdp_visual_counter_threshold") or 0.60)
            and counter_margin >= float(self.config.get("rdp_visual_text_margin") or 0.05)
        )
        return thresholds

    @staticmethod
    def _relative_roi(
        image: np.ndarray,
        box: Tuple[int, int, int, int],
        scale: float,
    ) -> np.ndarray:
        x1, y1, x2, y2 = box
        left = max(0, int(x1 * scale))
        top = max(0, int(y1 * scale))
        right = min(image.shape[1], int(x2 * scale))
        bottom = min(image.shape[0], int(y2 * scale))
        if right <= left or bottom <= top:
            return np.empty((0, 0), dtype=np.uint8)
        return cv2.cvtColor(image[top:bottom, left:right], cv2.COLOR_BGR2GRAY)

    def _match_zero(self, roi: np.ndarray) -> float:
        if roi.size == 0 or not self._single_dark_component(roi):
            return 0.0
        best = 0.0
        for scale in (0.75, 0.85, 0.95, 1.0, 1.05, 1.15):
            width = max(5, int(self.zero_template.shape[1] * scale))
            height = max(5, int(self.zero_template.shape[0] * scale))
            if width > roi.shape[1] or height > roi.shape[0]:
                continue
            template = cv2.resize(
                self.zero_template,
                (width, height),
                interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
            )
            response = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
            _, score, _, location = cv2.minMaxLoc(response)
            if score > best:
                x, y = location
                patch = roi[y:y + height, x:x + width]
                if self._single_dark_component(patch):
                    best = float(score)
        return best

    @staticmethod
    def _single_dark_component(patch: np.ndarray) -> bool:
        _, binary = cv2.threshold(patch, 120, 255, cv2.THRESH_BINARY_INV)
        _, stats, _ = cv2.connectedComponentsWithStats(binary, 8)[1:]
        components = [
            stat for stat in stats[1:]
            if stat[cv2.CC_STAT_AREA] >= 5
            and stat[cv2.CC_STAT_HEIGHT] >= 4
            and stat[cv2.CC_STAT_WIDTH] >= 3
        ]
        return len(components) == 1

    def _match_rendered_text(self, roi: np.ndarray, text: str) -> float:
        if roi.size == 0:
            return 0.0
        templates = self._text_template_cache.get(text)
        if templates is None:
            generated = []
            for font_path in self.font_paths:
                for font_size in (9, 10, 11, 12, 13, 14):
                    try:
                        generated.append(self._render_text(text, font_path, font_size))
                    except OSError:
                        continue
            templates = tuple(generated)
            self._text_template_cache[text] = templates
        best = 0.0
        for template in templates:
            for scale in (0.80, 0.90, 1.0, 1.10, 1.20):
                width = max(5, int(template.shape[1] * scale))
                height = max(5, int(template.shape[0] * scale))
                if width > roi.shape[1] or height > roi.shape[0]:
                    continue
                resized = cv2.resize(
                    template,
                    (width, height),
                    interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA,
                )
                response = cv2.matchTemplate(roi, resized, cv2.TM_CCOEFF_NORMED)
                _, score, _, _ = cv2.minMaxLoc(response)
                best = max(best, float(score))
        return best

    @staticmethod
    def _render_text(text: str, font_path: str, font_size: int) -> np.ndarray:
        font = ImageFont.truetype(font_path, font_size * 3)
        bounds = font.getbbox(text)
        width = max(8, bounds[2] - bounds[0] + 12)
        height = max(8, bounds[3] - bounds[1] + 12)
        image = Image.new("L", (width, height), 255)
        draw = ImageDraw.Draw(image)
        draw.text((6 - bounds[0], 6 - bounds[1]), text, font=font, fill=55)
        resampling = getattr(Image, "Resampling", Image)
        image = image.resize(
            (max(5, width // 3), max(5, height // 3)),
            resampling.LANCZOS,
        )
        return np.asarray(image)

    def _read_ready(self, run: SapVisualRun) -> bool:
        try:
            lines = run.ready_path.read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeDecodeError):
            return False
        if len(lines) < 4:
            return False
        try:
            remote_expected_records = int(lines[3].strip())
        except ValueError:
            return False
        return (
            lines[0].strip() == run.run_id
            and lines[1].strip().upper() == run.expected_csv_hash
            and lines[2].strip().upper() == run.expected_csv_hash
            and remote_expected_records == run.expected_records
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

    def _success_result(
        self,
        run: SapVisualRun,
        state: str,
        scores: Dict[str, float],
        crash_dialog_detected: bool,
        started_at: float,
    ) -> Dict[str, object]:
        return {
            "state": state,
            "visual_verification": True,
            "verification_method": "OPENCV_TEMPLATE_MATCHING",
            "expected_records": run.expected_records,
            "processed": run.expected_records,
            "total": run.expected_records,
            "errors_detected": 0,
            "percent": 100,
            "csv_sha256": run.expected_csv_hash,
            "csv_verified": True,
            "crash_dialog_detected": crash_dialog_detected,
            "visual_scores": dict(scores),
            "duration_seconds": round(time.monotonic() - started_at, 2),
        }

    def _save_capture(self, tag: str) -> None:
        try:
            frame = self._capture_frame()
            self._save_frame(frame, tag)
        except Exception as exc:
            self.logger.warning(f"No se pudo guardar captura de verificación visual: {exc}")

    def _save_frame(self, frame: np.ndarray, tag: str) -> None:
        output = Path(str(self.config.get("output_dir"))) / "rdp-debug"
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{tag}_{int(time.time())}.png"
        if not cv2.imwrite(str(path), frame):
            raise OSError(f"No se pudo guardar la captura: {path}")
        self.logger.info(f"Captura visual DTW guardada: {path}")

    def cleanup(self, run: SapVisualRun) -> None:
        for path in (run.job_path, run.ready_path, run.error_path):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                self.logger.warning(f"No se pudo limpiar archivo de coordinación OneDrive {path}: {exc}")
