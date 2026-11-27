from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import Config
from src.import_history import ImportHistory, ImportHistoryError


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Consulta o resuelve manualmente un registro del historial JSON. "
            "Usar únicamente después de revisar SAP y OLOG/LOG1."
        )
    )
    parser.add_argument("--rut", required=True, help="RUT de la empresa.")
    parser.add_argument("--fecha", required=True, help="Fecha bancaria YYYY-MM-DD.")
    parser.add_argument(
        "--accion",
        choices=("mostrar", "confirmar", "reintentar"),
        default="mostrar",
        help="mostrar: consulta; confirmar: marcar COMPLETADO; reintentar: habilitar reintento.",
    )
    parser.add_argument("--log-id", help="LogID de OLOG requerido para --accion confirmar.")
    parser.add_argument("--motivo", help="Justificación de la resolución manual.")
    args = parser.parse_args()

    try:
        target_date = date.fromisoformat(args.fecha)
    except ValueError:
        parser.error("--fecha debe tener formato YYYY-MM-DD.")

    if args.accion in ("confirmar", "reintentar") and not args.motivo:
        parser.error("--motivo es obligatorio para confirmar o habilitar un reintento.")
    if args.accion == "confirmar" and not args.log_id:
        parser.error("--log-id es obligatorio para confirmar una importación.")

    config = Config.load(ROOT)
    history = ImportHistory(str(config.get("output_dir")))

    try:
        current = history.read(args.rut, target_date)
        if current is None:
            print("No existe un registro de historial para esa empresa y fecha.")
            return 1

        if args.accion == "mostrar":
            import json
            print(json.dumps(current, ensure_ascii=False, indent=2))
            return 0

        if args.accion == "reintentar" and current.get("estado") in {
            "COMPLETADO", "SIN_MOVIMIENTOS_CONFIRMADO"
        }:
            print(
                "No se permite reabrir automáticamente una fecha ya resuelta. "
                "Verifica el caso y realiza una corrección controlada del historial si corresponde.",
                file=sys.stderr,
            )
            return 2

        if args.accion == "confirmar":
            details = {
                "resuelto_manualmente": True,
                "motivo_revision": args.motivo,
                "dtw_log_id": args.log_id,
                "run_id": current.get("run_id"),
                "sha256": current.get("sha256"),
                "movimientos_esperados": current.get("movimientos_esperados"),
                "movimientos_importados": current.get("movimientos_importados"),
                "metodo_verificacion": current.get("metodo_verificacion"),
            }
            state = "COMPLETADO"
        else:
            details = {
                "reabierto_manualmente": True,
                "motivo_revision": args.motivo,
            }
            state = "FALLIDO_REINTENTABLE"

        history.write(args.rut, target_date, state, details)
        print(f"Historial actualizado: {args.rut} {target_date.isoformat()} -> {state}")
        return 0
    except ImportHistoryError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
