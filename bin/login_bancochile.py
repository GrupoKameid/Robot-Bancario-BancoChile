                                                                                                                                 

    
                                                                                 
                                                                         
                                                                                            
                                                                                                  
                                                                                        

                                                                      
                                                                 
                                                                          
                                                                         
           
   

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, date
from zoneinfo import ZoneInfo
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.bancochile_scraper import (
    BancoChileError,
    BancoChileScraper,
    BancoChileSettings,
    COMPANY_NAME_BY_RUT,
    EXCLUDED_COMPANY_RUTS,
    rut_digits,
)
from src.browser import Browser
from src.config import Config
from src.lock import Lock, LockError
from src.logger import Logger
from src.business_calendar import (
    BusinessCalendarError,
    is_chile_business_day,
    previous_chile_business_day,
)
from src.import_history import (
    ImportHistory,
    ImportHistoryBlockedError,
    ImportHistoryError,
)
from src.remote_desktop import RemoteDesktop, RemoteDesktopError
from src.sap_csv_builder import (
    SapCsvBuilder,
    SapCsvBuilderError,
    SapCsvNoMovementsError,
)

def _write_import_manifest(path: Path, imports: list, expected_total: int) -> None:
    data = {
        "ok": len(imports) == expected_total and all(
            item.get("estado") == "COMPLETADO" for item in imports
        ),
        "cartolas_esperadas": expected_total,
        "cartolas_procesadas": len(imports),
        "actualizado": datetime.now().astimezone().isoformat(timespec="seconds"),
        "importaciones": imports,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--headless", action="store_true", help="Navegador sin ventana.")
    parser.add_argument("--keep-open", action="store_true", help="Dejar el navegador abierto para diagnóstico manual.")
    parser.add_argument("--close", action="store_true",
                        help="Cerrar el navegador al terminar (comportamiento predeterminado).")
    parser.add_argument("--login-only", action="store_true", help="Solo login; no entra a saldos y movimientos.")
    args = parser.parse_args()

    config = Config.load(ROOT)
    logger = Logger(config)
    settings = BancoChileSettings.from_env(config)
    remote_desktop = RemoteDesktop(config, logger)

    history: Optional[ImportHistory] = None
    company_work: list[dict] = []
    target_date: Optional[date] = None

    # El modo de diagnóstico --login-only puede ejecutarse manualmente cualquier día.
    # La tarea automática de cartolas, en cambio, termina antes de abrir Selenium en
    # sábados, domingos y feriados chilenos.
    if not args.login_only:
        try:
            today_chile = datetime.now(ZoneInfo("America/Santiago")).date()
            if not is_chile_business_day(today_chile):
                logger.info(
                    f"Ejecución omitida: {today_chile:%d/%m/%Y} es sábado, domingo "
                    "o feriado en Chile. No se iniciará Selenium ni DTW."
                )
                return 0
            target_date = previous_chile_business_day(today_chile)
        except BusinessCalendarError as exc:
            logger.error(f"No se pudo determinar el calendario bancario chileno: {exc}")
            return 3

        configured_company_ruts = [
            rut.strip() for rut in settings.company_ruts if rut.strip()
        ]
        excluded_company_ruts = [
            rut for rut in configured_company_ruts
            if rut_digits(rut) in EXCLUDED_COMPANY_RUTS
        ]
        company_ruts = [
            rut for rut in configured_company_ruts
            if rut_digits(rut) not in EXCLUDED_COMPANY_RUTS
        ]

        for rut in excluded_company_ruts:
            company_name = COMPANY_NAME_BY_RUT.get(rut_digits(rut), rut)
            logger.info(
                f"Se omite {company_name} ({rut}): empresa excluida "
                "de la descarga y generación de CSV para SAP."
            )

        if not company_ruts:
            logger.error(
                "No hay RUT de empresas habilitados. Define BANCOCHILE_EMPRESA_RUTS en .env."
            )
            return 2

        history = ImportHistory(str(config.get("output_dir")), logger)
        legacy_manifest = Path(str(config.get("output_dir"))) / "sap-imports-last.json"
        history.bootstrap_from_last_manifest(legacy_manifest)

        logger.info(
            f"Fecha de ejecución Chile: {today_chile:%d/%m/%Y}. "
            f"Fecha bancaria límite: {target_date:%d/%m/%Y}."
        )

        try:
            for company_rut in company_ruts:
                company_name = COMPANY_NAME_BY_RUT.get(rut_digits(company_rut), "")
                if not company_name:
                    raise BancoChileError(
                        f"No se encontró el nombre de la empresa para el RUT {company_rut}. "
                        "Revisa COMPANY_NAME_BY_RUT en src/bancochile_scraper.py."
                    )
                dates = history.plan_dates(company_rut, target_date)
                if dates:
                    company_work.append({
                        "company_rut": company_rut,
                        "company_name": company_name,
                        "dates": dates,
                    })
                    logger.info(
                        f"{company_name} ({company_rut}): fechas bancarias pendientes: "
                        f"{', '.join(d.isoformat() for d in dates)}."
                    )
                else:
                    logger.info(
                        f"{company_name} ({company_rut}): no hay fechas pendientes hasta "
                        f"{target_date.isoformat()}; no se descargará ni importará nuevamente."
                    )
        except ImportHistoryBlockedError as exc:
            logger.error(str(exc))
            return 4
        except ImportHistoryError as exc:
            logger.error(f"No se pudo consultar el historial JSON: {exc}")
            return 4
        except BusinessCalendarError as exc:
            logger.error(f"No se pudo construir la lista de días bancarios pendientes: {exc}")
            return 3

        if not company_work:
            logger.info(
                "No hay cartolas bancarias pendientes para ninguna empresa. "
                "La ejecución termina sin abrir Selenium ni conectarse a RDP."
            )
            return 0

        # Persistir la cola planificada antes de abrir Selenium. Si el proceso se
        # interrumpe a mitad de la descarga, las empresas/fechas aún no iniciadas
        # también permanecerán pendientes para la siguiente ejecución.
        for company in company_work:
            for planned_date in company["dates"]:
                if history.read(company["company_rut"], planned_date) is None:
                    history.write(
                        company["company_rut"],
                        planned_date,
                        "PENDIENTE",
                        {"empresa": company["company_name"]},
                    )

        try:
            remote_desktop.validate_automation_configuration()
        except RemoteDesktopError as exc:
            logger.error(f"Configuración de importación SAP incompleta: {exc}")
            return 3

    lock = Lock(str(Path(str(config.get("log_dir"))) / "bancochile.lock"))
    try:
        lock.acquire()
    except LockError as exc:
        logger.error(str(exc))
        return 1

    keep_open = bool(args.keep_open and not args.close)
    driver = None
    try:
        logger.info("==========================================")
        logger.info("Inicio: login Portal Empresas Banco de Chile")

        config._data["headless"] = bool(args.headless)
        driver = Browser(config).start(
            profile_dir=settings.profile_dir,
            headless=bool(args.headless),
        )

        scraper = BancoChileScraper(config, logger, settings)
        scraper.login(driver)
        logger.info(f"Sesión iniciada. URL: {driver.current_url}")

        if args.login_only:
            return 0

        assert history is not None and target_date is not None
        downloaded: list[dict] = []

        # Descargar por empresa y por fecha. Se pasa target_date explícitamente para
        # que una recuperación de atrasos no dependa de la fecha actual del sistema.
        total_download_tasks = sum(len(item["dates"]) for item in company_work)
        task_index = 0
        for company in company_work:
            company_rut = company["company_rut"]
            company_name = company["company_name"]
            logger.info("------------------------------------------")
            logger.info(f"Empresa: {company_name} ({company_rut})")
            scraper.select_empresa(driver, company_rut)
            scraper.open_saldos_y_movimientos(driver)

            for requested_date in company["dates"]:
                task_index += 1
                history.write(
                    company_rut,
                    requested_date,
                    "DESCARGA_EN_PROCESO",
                    {
                        "empresa": company_name,
                        "objetivo_tarea": "descargar_y_verificar_cartola",
                    },
                    increment_attempt=True,
                )
                logger.info(
                    f"Descarga {task_index}/{total_download_tasks}: {company_name}, "
                    f"fecha bancaria {requested_date:%d/%m/%Y}."
                )
                try:
                    excel_path = scraper.download_saldos_y_movimientos_excel(
                        driver,
                        company_rut=company_rut,
                        target_date=requested_date,
                    )
                except Exception as exc:
                    history.write(
                        company_rut,
                        requested_date,
                        "FALLIDO_REINTENTABLE",
                        {
                            "empresa": company_name,
                            "error_etapa": "DESCARGA",
                            "error": f"{type(exc).__name__}: {exc}",
                        },
                    )
                    raise BancoChileError(
                        f"Falló la descarga de {company_name} para "
                        f"{requested_date:%d/%m/%Y}: {exc}"
                    ) from exc

                history.write(
                    company_rut,
                    requested_date,
                    "DESCARGA_COMPLETADA",
                    {
                        "empresa": company_name,
                        "archivo_excel": str(excel_path),
                    },
                )
                downloaded.append({
                    "path": excel_path,
                    "company_rut": company_rut,
                    "company_name": company_name,
                    "fecha_objetivo": requested_date,
                })
                logger.info(
                    f"Cartola descargada: {excel_path} ({requested_date:%d/%m/%Y})."
                )

        logger.info(
            f"Proceso bancario completo: {len(downloaded)}/{total_download_tasks} "
            "cartolas descargadas."
        )

        sap_builder = SapCsvBuilder(config, logger)
        sap_results = []
        sap_errors = []
        for item in downloaded:
            company_rut = item["company_rut"]
            requested_date = item["fecha_objetivo"]
            company_name = item["company_name"]
            try:
                sap_result = sap_builder.build_cartola(
                    cartola_path=item["path"],
                    empresa_rut=company_rut,
                    fecha_objetivo=requested_date,
                    empresa_nombre=company_name,
                )
            except SapCsvNoMovementsError as exc:
                history.write(
                    company_rut,
                    requested_date,
                    "SIN_MOVIMIENTOS_CONFIRMADO",
                    {
                        "empresa": company_name,
                        "archivo_excel": str(item["path"]),
                        "movimientos_esperados": 0,
                        "movimientos_importados": 0,
                        "detalle": str(exc),
                    },
                )
                logger.info(
                    f"{company_name} ({requested_date:%d/%m/%Y}): cartola válida sin "
                    "filas de movimientos; se registra como fecha resuelta y no se ejecuta DTW."
                )
                continue
            except SapCsvBuilderError as exc:
                message = f"{Path(item['path']).name}: {exc}"
                history.write(
                    company_rut,
                    requested_date,
                    "FALLIDO_REINTENTABLE",
                    {
                        "empresa": company_name,
                        "archivo_excel": str(item["path"]),
                        "error_etapa": "GENERACION_CSV",
                        "error": str(exc),
                    },
                )
                sap_errors.append(message)
                logger.error(f"No se pudo generar la estructura SAP: {message}")
                continue

            sap_results.append(sap_result)
            history.write(
                company_rut,
                requested_date,
                "CSV_GENERADO",
                {
                    "empresa": company_name,
                    "archivo_excel": str(item["path"]),
                    "archivo_sap": sap_result.archivo_sap,
                    "movimientos_esperados": sap_result.filas,
                    "codigo_cuenta": sap_result.codigo_cuenta,
                },
            )

        manifest_path = sap_builder.write_manifest(sap_results, sap_errors)
        logger.info(
            f"Estructuras SAP generadas: {len(sap_results)}. Resumen: {manifest_path}"
        )
        if sap_errors:
            raise BancoChileError(
                "Una o más cartolas no pudieron convertirse a CSV SAP. "
                "No se iniciará DTW hasta corregir esos errores. Revisa el resumen y el historial JSON."
            )

        if not sap_results:
            logger.info(
                "Todas las fechas descargadas fueron confirmadas sin movimientos. "
                "No es necesario abrir RDP ni ejecutar DTW."
            )
            return 0

        if driver is not None and not keep_open:
            try:
                driver.quit()
            except Exception as exc:
                logger.warning(f"No se pudo cerrar Chrome limpiamente antes de RDP: {exc}")
            finally:
                driver = None

        try:
            remote_desktop.connect()
            remote_desktop.prepare_dtw_database_verification()
        except RemoteDesktopError as exc:
            logger.error(f"No se pudo preparar la verificación de DTW mediante dtw.mdb: {exc}")
            return 3

        import_manifest_path = Path(str(config.get("output_dir"))) / "sap-imports-last.json"
        import_results = []
        _write_import_manifest(import_manifest_path, import_results, len(sap_results))

        for index, sap_result in enumerate(sap_results, start=1):
            import_date = date.fromisoformat(sap_result.fecha)
            history.write(
                sap_result.empresa_rut,
                import_date,
                "IMPORTACION_EN_PROCESO",
                {
                    "empresa": sap_result.empresa_nombre,
                    "archivo_sap": sap_result.archivo_sap,
                    "movimientos_esperados": sap_result.filas,
                },
            )

            def persist_prepared_run(run_id: str, rut=sap_result.empresa_rut, day=import_date) -> None:
                history.write(
                    rut,
                    day,
                    "IMPORTACION_EN_PROCESO",
                    {
                        "run_id": run_id,
                        "archivo_sap": sap_result.archivo_sap,
                        "movimientos_esperados": sap_result.filas,
                    },
                )

            try:
                import_result = remote_desktop.process_cartola(
                    csv_path=sap_result.archivo_sap,
                    expected_records=sap_result.filas,
                    company_name=sap_result.empresa_nombre,
                    company_rut=sap_result.empresa_rut,
                    index=index,
                    total=len(sap_results),
                    on_run_prepared=persist_prepared_run,
                )
            except Exception as exc:
                failed_result = dict(remote_desktop.last_import_details)
                failed_result.update({
                    "fecha_movimientos": import_date.isoformat(),
                    "estado": "FALLIDO_O_NO_CONFIRMADO",
                    "error": f"{type(exc).__name__}: {exc}",
                })
                state = (
                    "NO_CONFIRMADO"
                    if failed_result.get("run_id")
                    else "FALLIDO_REINTENTABLE"
                )
                history.write(
                    sap_result.empresa_rut,
                    import_date,
                    state,
                    {
                        "empresa": sap_result.empresa_nombre,
                        "archivo_sap": sap_result.archivo_sap,
                        "movimientos_esperados": sap_result.filas,
                        "run_id": failed_result.get("run_id"),
                        "sha256": failed_result.get("sha256"),
                        "dtw_log_id": failed_result.get("log_id"),
                        "error_etapa": "IMPORTACION_DTW",
                        "error": failed_result["error"],
                    },
                )
                import_results.append(failed_result)
                _write_import_manifest(
                    import_manifest_path,
                    import_results,
                    len(sap_results),
                )
                logger.error(
                    f"Se detiene la secuencia en {sap_result.empresa_nombre} "
                    f"({import_date:%d/%m/%Y}): {type(exc).__name__}: {exc}"
                )
                logger.error(
                    f"No se intentarán las siguientes cartolas. Registro: {import_manifest_path}"
                )
                return 3

            # Desde aquí DTW ya fue confirmado. Un fallo al escribir el manifiesto
            # resumido no debe degradar el estado COMPLETADO del historial principal.
            import_result["fecha_movimientos"] = import_date.isoformat()
            import_result["empresa_rut"] = sap_result.empresa_rut
            history.write(
                sap_result.empresa_rut,
                import_date,
                "COMPLETADO",
                {
                    "empresa": sap_result.empresa_nombre,
                    "archivo_sap": sap_result.archivo_sap,
                    "movimientos_esperados": sap_result.filas,
                    "movimientos_importados": import_result.get("registros_exitosos"),
                    "sha256": import_result.get("sha256"),
                    "run_id": import_result.get("run_id"),
                    "dtw_log_id": import_result.get("log_id"),
                    "metodo_verificacion": import_result.get("metodo_verificacion"),
                    "fecha_procesamiento": import_result.get("fecha_hora_dtw"),
                },
            )
            import_results.append(import_result)
            _write_import_manifest(
                import_manifest_path,
                import_results,
                len(sap_results),
            )

        logger.info(
            f"Importación SAP completada: {len(import_results)}/{len(sap_results)} cartolas. "
            f"Resumen: {import_manifest_path}"
        )
        return 0
    except BancoChileError as exc:
        logger.error(str(exc))
        return 2
    except ImportHistoryError as exc:
        logger.error(f"Error en el historial JSON: {exc}")
        return 4
    except Exception as exc:
        logger.error(f"Error inesperado: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if driver is not None:
            if keep_open:
                try:
                    input("Enter para cerrar el navegador… ")
                except EOFError:
                    pass
            try:
                driver.quit()
            except Exception as exc:
                logger.warning(f"No se pudo cerrar Chrome al finalizar: {exc}")
        lock.release()

if __name__ == "__main__":
    sys.exit(main())
