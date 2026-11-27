"""Historial persistente de cartolas mediante archivos JSON (sin base de datos)."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from .business_calendar import iter_chile_business_days


TERMINAL_STATES = frozenset({
    "COMPLETADO",
    "SIN_MOVIMIENTOS_CONFIRMADO",
})

BLOCKING_STATES = frozenset({
    "IMPORTACION_EN_PROCESO",
    "NO_CONFIRMADO",
})

RETRYABLE_STATES = frozenset({
    "PENDIENTE",
    "DESCARGA_EN_PROCESO",
    "DESCARGA_COMPLETADA",
    "CSV_GENERADO",
    "FALLIDO_REINTENTABLE",
})


class ImportHistoryError(RuntimeError):
    """Error al leer o actualizar el historial JSON."""


class ImportHistoryBlockedError(ImportHistoryError):
    """Existe una importación cuyo resultado requiere revisión antes de reintentar."""


class ImportHistory:
    def __init__(self, output_dir: str | Path, logger: Any = None) -> None:
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.history_dir = self.output_dir / "import-history"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.logger = logger

    @staticmethod
    def _now() -> str:
        return datetime.now(ZoneInfo("America/Santiago")).isoformat(timespec="seconds")

    @staticmethod
    def normalize_rut(rut: str) -> str:
        value = re.sub(r"[^0-9Kk]", "", str(rut or "")).upper()
        if not value:
            raise ImportHistoryError("No se puede crear historial sin RUT de empresa.")
        return value

    def record_path(self, company_rut: str, target_date: date) -> Path:
        rut = self.normalize_rut(company_rut)
        return self.history_dir / rut / f"{target_date.isoformat()}.json"

    def read(self, company_rut: str, target_date: date) -> Optional[Dict[str, Any]]:
        path = self.record_path(company_rut, target_date)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ImportHistoryError(
                f"El historial existe, pero no se puede leer: {path}. "
                "No se reintentará la importación para evitar duplicados."
            ) from exc
        if not isinstance(data, dict):
            raise ImportHistoryError(f"El historial no contiene un objeto JSON: {path}")
        expected_rut = self.normalize_rut(company_rut)
        if self.normalize_rut(str(data.get("empresa_rut", ""))) != expected_rut:
            raise ImportHistoryError(f"El RUT del historial no coincide: {path}")
        if data.get("fecha_movimientos") != target_date.isoformat():
            raise ImportHistoryError(f"La fecha del historial no coincide con el nombre del archivo: {path}")
        return data

    def write(
        self,
        company_rut: str,
        target_date: date,
        state: str,
        details: Optional[Dict[str, Any]] = None,
        *,
        increment_attempt: bool = False,
    ) -> Dict[str, Any]:
        path = self.record_path(company_rut, target_date)
        current = self.read(company_rut, target_date) or {}
        details = details or {}
        data = dict(current)
        previous_state = data.get("estado")
        if previous_state and previous_state != state:
            # No arrastrar errores ni resultados de un intento anterior al nuevo estado.
            for key in (
                "error", "error_etapa", "detalle", "run_id", "dtw_log_id",
                "sha256", "fecha_procesamiento", "metodo_verificacion",
                "movimientos_importados", "registros_dtw", "registros_exitosos",
                "registros_fallidos", "archivo_errores_dtw",
            ):
                data.pop(key, None)
        data.update({
            "banco": "Banco de Chile",
            "tipo_cartola": "saldos_movimientos",
            "empresa_rut": str(company_rut),
            "fecha_movimientos": target_date.isoformat(),
            "estado": state,
            "actualizado": self._now(),
        })
        if "creado" not in data:
            data["creado"] = data["actualizado"]
        if increment_attempt:
            data["intentos"] = int(data.get("intentos", 0)) + 1
        else:
            data.setdefault("intentos", 0)
        data.update(details)

        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ImportHistoryError(f"No se pudo guardar el historial {path}: {exc}") from exc
        return data

    def bootstrap_from_last_manifest(self, manifest_path: str | Path) -> int:
        """Importa como línea base las cargas COMPLETADO del manifiesto antiguo.

        Esto evita que la primera ejecución con el historial nuevo repita la última
        fecha que ya fue importada por la versión anterior del proyecto.
        """
        manifest = Path(manifest_path)
        if not manifest.is_file():
            return 0
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            if self.logger:
                self.logger.warning(
                    f"No se pudo inicializar el historial desde {manifest}: {exc}. "
                    "Se continuará sin importar una línea base antigua."
                )
            return 0

        imports = payload.get("importaciones", []) if isinstance(payload, dict) else []
        if not isinstance(imports, list):
            return 0

        seeded = 0
        for item in imports:
            if not isinstance(item, dict):
                continue
            rut = str(item.get("empresa_rut") or "").strip()
            if not rut:
                continue
            target = self._date_from_legacy_item(item)
            if target is None:
                if self.logger:
                    self.logger.warning(
                        "No se pudo deducir la fecha de un registro del manifiesto anterior "
                        f"para {rut}; no se usará como línea base."
                    )
                continue
            path = self.record_path(rut, target)
            if path.exists():
                continue

            legacy_state = str(item.get("estado") or "").upper()
            if legacy_state == "COMPLETADO":
                new_state = "COMPLETADO"
            else:
                # Un manifiesto antiguo no permite saber si DTW alcanzó a cargar
                # parcialmente antes del fallo. Se bloquea la repetición automática.
                new_state = "NO_CONFIRMADO"

            self.write(
                rut,
                target,
                new_state,
                {
                    "origen_historial": "bootstrap_sap_imports_last.json",
                    "estado_manifiesto_anterior": legacy_state,
                    "run_id": item.get("run_id"),
                    "sha256": item.get("sha256"),
                    "dtw_log_id": item.get("log_id"),
                    "movimientos_esperados": item.get("movimientos_cartola_esperados"),
                    "movimientos_importados": item.get("registros_exitosos"),
                    "metodo_verificacion": item.get("metodo_verificacion"),
                    "fecha_procesamiento": item.get("fecha_hora_dtw"),
                    "detalle": item.get("error") if new_state == "NO_CONFIRMADO" else None,
                },
            )
            seeded += 1

        if seeded and self.logger:
            self.logger.info(
                f"Historial JSON inicializado con {seeded} registro(s) "
                f"del manifiesto anterior: {manifest}."
            )
        return seeded

    @staticmethod
    def _date_from_legacy_item(item: Dict[str, Any]) -> Optional[date]:
        for key in ("fecha_movimientos", "fecha_objetivo", "fecha"):
            raw = str(item.get(key) or "").strip()
            if raw:
                try:
                    return date.fromisoformat(raw[:10])
                except ValueError:
                    pass
        for key in ("archivo_origen", "archivo_sap"):
            raw = str(item.get(key) or "")
            match = re.search(r"(?:Estructura_SAP-|cartola_)(\d{2}-\d{2}-\d{4})", raw, re.IGNORECASE)
            if match:
                try:
                    return datetime.strptime(match.group(1), "%d-%m-%Y").date()
                except ValueError:
                    pass
        return None

    def plan_dates(self, company_rut: str, target_date: date) -> List[date]:
        """Lista fechas bancarias pendientes hasta target_date, en orden cronológico.

        En una instalación nueva, sin historial previo, se procesa solamente la fecha
        objetivo actual. Si ya existe historial, se recuperan los días bancarios
        posteriores a la última fecha resuelta.
        """
        rut = self.normalize_rut(company_rut)
        company_dir = self.history_dir / rut
        records: Dict[date, Dict[str, Any]] = {}
        if company_dir.exists():
            for path in sorted(company_dir.glob("*.json")):
                try:
                    record_date = date.fromisoformat(path.stem)
                except ValueError:
                    continue
                record = self.read(rut, record_date)
                if record is not None:
                    records[record_date] = record

        blockers = [
            (record_date, record.get("estado"))
            for record_date, record in records.items()
            if record_date <= target_date and record.get("estado") in BLOCKING_STATES
        ]
        if blockers:
            detail = ", ".join(
                f"{d.isoformat()} ({state})" for d, state in sorted(blockers)
            )
            raise ImportHistoryBlockedError(
                f"La empresa {company_rut} tiene una importación cuyo resultado no está "
                f"confirmado: {detail}. No se repetirá automáticamente. Revisa SAP/OLOG/LOG1 "
                "y resuelve el JSON de historial antes de continuar."
            )

        resolved_dates = [
            record_date
            for record_date, record in records.items()
            if record_date <= target_date and record.get("estado") in TERMINAL_STATES
        ]
        retryable_dates = [
            record_date
            for record_date, record in records.items()
            if record_date <= target_date and record.get("estado") in RETRYABLE_STATES
        ]

        if resolved_dates:
            start = max(resolved_dates) + timedelta(days=1)
            if retryable_dates:
                start = min(start, min(retryable_dates))
            candidates = list(iter_chile_business_days(start, target_date))
        elif retryable_dates:
            candidates = list(iter_chile_business_days(min(retryable_dates), target_date))
        else:
            # Primera ejecución: no inferir ni importar un histórico desconocido.
            candidates = [target_date]

        pending: List[date] = []
        for candidate in candidates:
            record = records.get(candidate)
            if record and record.get("estado") in TERMINAL_STATES:
                continue
            if record and record.get("estado") in BLOCKING_STATES:
                raise ImportHistoryBlockedError(
                    f"La fecha {candidate.isoformat()} de {company_rut} requiere revisión manual."
                )
            pending.append(candidate)
        return pending
