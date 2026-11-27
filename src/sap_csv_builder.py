                                                                         

                                                                        
                                                                            
                                                                         
                                                                             
   

from __future__ import annotations

import csv
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass
from io import BytesIO
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from openpyxl import load_workbook

class SapCsvBuilderError(RuntimeError):
    pass


class SapCsvNoMovementsError(SapCsvBuilderError):
    """La cartola tiene una tabla reconocible, pero no contiene filas de movimientos."""
    pass

ENCABEZADO_COMPLETO = [
    "Sequence",
    "AccountCode",
    "Reference",
    "DueDate",
    "Memo",
    "DebitAmount",
    "CreditAmount",
    "ExternalCode",
    "CardCode",
    "CardName",
    "StatementNumber",
    "InvoiceNumber",
    "PaymentCreated",
    "VisualOrder",
    "DocNumberType",
    "PaymentReference",
]

ENCABEZADO_CORTO = [
    "Sequence",
    "AcctCode",
    "Ref",
    "DueDate",
    "Memo",
    "DebAmount",
    "CredAmnt",
    "ExternCode",
    "CardCode",
    "CardName",
    "StatemNo",
    "DocNum",
    "PaymCreat",
    "VisOrder",
    "DocNumType",
    "PaymentRef",
]

CUENTAS_SAP_POR_EMPRESA = {
    "akr": "1101208",
    "vastus": "1101205",
    "kameid": "1101202",
    "onix": "1101207",
    "cerro grande": "1101210",
}

SINONIMOS = {
    "fecha": ("fecha", "fecha movimiento", "fecha transaccion"),
    "descripcion": ("descripcion", "glosa", "detalle", "concepto"),
    "nro_docto": (
        "nro docto",
        "no docto",
        "n docto",
        "num docto",
        "numero docto",
        "nro documento",
        "no documento",
        "numero documento",
        "documento",
        "nro operacion",
        "numero operacion",
    ),
    "cargos": ("cargos", "cargo", "debito", "debitos", "giros"),
    "abonos": ("abonos", "abono", "credito", "creditos", "depositos"),
}

@dataclass
class Movimiento:
    fecha: date
    descripcion: str
    nro_docto: str
    cargos: str
    abonos: str

@dataclass
class ResultadoSapCsv:
    cartola: str
    archivo_sap: str
    fecha: str
    codigo_cuenta: str
    empresa_rut: str
    empresa_nombre: str
    filas: int

class SapCsvBuilder:
    def __init__(self, config: Any, logger: Any) -> None:
        self.config = config
        self.logger = logger
        self.root = Path(str(config.get("root")))
        self.output_dir = self._resolver_directorio_salida()
        self.date_format = (os.getenv("SAP_DUE_DATE_FORMAT", "YYYYMMDD").strip().upper() or "YYYYMMDD")
        self.csv_encoding = (os.getenv("SAP_CSV_ENCODING", "cp1252").strip() or "cp1252")

    def build_cartola(
        self,
        cartola_path: str,
        empresa_rut: str = "",
        fecha_objetivo: Optional[date] = None,
        empresa_nombre: str = "",
    ) -> ResultadoSapCsv:
                                                                             

                                                                            
                                           
           
        source = Path(cartola_path)
        if not source.is_file():
            raise SapCsvBuilderError(f"No existe la cartola: {source}")

        hojas = self._leer_libro(source)
        lectura = self._buscar_movimientos(hojas, source.name)
        movimientos = lectura[0]
        nombre_hoja = lectura[1]
        fila_encabezado = lectura[2]

        if not movimientos:
            raise SapCsvNoMovementsError(
                f"La cartola {source.name} contiene una tabla reconocible sin filas de movimientos."
            )

        if fecha_objetivo is None:
            fecha_objetivo = max(m.fecha for m in movimientos)
            self.logger.warning(
                f"{source.name}: no se indicó fecha objetivo; se utilizará la fecha más reciente "
                f"({fecha_objetivo:%d/%m/%Y})."
            )

        movimientos_dia = [m for m in movimientos if m.fecha == fecha_objetivo]
        if not movimientos_dia:
            disponibles = sorted({m.fecha for m in movimientos})
            ultimas = ", ".join(f"{d:%d/%m/%Y}" for d in disponibles[-6:])
            raise SapCsvBuilderError(
                f"No hay movimientos del {fecha_objetivo:%d/%m/%Y} en {source.name}. "
                f"Fechas encontradas: {ultimas}."
            )

        empresa_nombre = self._resolver_nombre_empresa(empresa_nombre, source)
        codigo_cuenta = self._codigo_cuenta(empresa_rut, empresa_nombre)
        output_path = self._ruta_salida(source, fecha_objetivo)
        self._escribir_csv(output_path, movimientos_dia, codigo_cuenta)

        etiqueta_empresa = empresa_nombre or empresa_rut or "sin identificar"
        self.logger.info(
            f"Estructura SAP creada: {output_path} ({len(movimientos_dia)} movimiento(s), "
            f"empresa {etiqueta_empresa}, cuenta {codigo_cuenta}, "
            f"hoja '{nombre_hoja}', encabezado fila {fila_encabezado})."
        )
        return ResultadoSapCsv(
            cartola=str(source),
            archivo_sap=str(output_path),
            fecha=fecha_objetivo.isoformat(),
            codigo_cuenta=codigo_cuenta,
            empresa_rut=empresa_rut,
            empresa_nombre=empresa_nombre,
            filas=len(movimientos_dia),
        )

    def write_manifest(
        self,
        resultados: Sequence[ResultadoSapCsv],
        errores: Optional[Sequence[str]] = None,
    ) -> Path:
                                                                            
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = Path(str(self.config.get("output_dir"))) / "estructura-sap-csv-last.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "ok": not bool(errores),
            "archivos_generados": [asdict(r) for r in resultados],
            "errores": list(errores or []),
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def _resolver_directorio_salida(self) -> Path:
        raw = (os.getenv("SAP_CSV_OUTPUT_DIR") or "./output/estructura-carga-sap-csv").strip()
        path = Path(raw)
        return path if path.is_absolute() else self.root / path

    def _ruta_salida(self, cartola: Path, fecha: date) -> Path:
        stem = cartola.stem
        stem = re.sub(r"^cartola_", "", stem, flags=re.IGNORECASE)
        fecha_en_nombre = re.match(r"^\d{2}-\d{2}-\d{4}_?", stem)
        empresa = stem[fecha_en_nombre.end():] if fecha_en_nombre else stem
        empresa = self._slug(empresa) or "empresa"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return self.output_dir / f"Estructura_SAP-{fecha:%d-%m-%Y}-{empresa}.csv"

    @staticmethod
    def _slug(texto: str) -> str:
        normalizado = unicodedata.normalize("NFKD", texto or "")
        ascii_text = normalizado.encode("ascii", "ignore").decode("ascii")
        ascii_text = re.sub(r"[^A-Za-z0-9_-]+", "_", ascii_text).strip("_-")
        return ascii_text[:60]

    def _resolver_nombre_empresa(self, empresa_nombre: str, cartola: Path) -> str:
                                                                                        
        nombre = (empresa_nombre or os.getenv("SAP_COMPANY_NAME") or "").strip()
        if nombre:
            return nombre

        stem = re.sub(r"^cartola_", "", cartola.stem, flags=re.IGNORECASE)
        fecha_en_nombre = re.match(r"^\d{2}-\d{2}-\d{4}_?", stem)
        if fecha_en_nombre:
            return stem[fecha_en_nombre.end():].replace("_", " ").strip()
        return ""

    @staticmethod
    def _normalizar_empresa(nombre: str) -> str:
                                                                              
        normalizado = unicodedata.normalize("NFKD", nombre or "")
        ascii_text = normalizado.encode("ascii", "ignore").decode("ascii")
        return re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).strip()

    def _codigo_cuenta(self, empresa_rut: str, empresa_nombre: str = "") -> str:
                                                                                              
        empresa_key = self._normalizar_empresa(empresa_nombre)
        if empresa_key in CUENTAS_SAP_POR_EMPRESA:
            return CUENTAS_SAP_POR_EMPRESA[empresa_key]

        codigo_default = (os.getenv("SAP_ACCOUNT_CODE") or "1101208").strip()
        raw_map = os.getenv("SAP_ACCOUNT_CODES_BY_RUT", "").strip()
        if raw_map:
            try:
                mapping = json.loads(raw_map)
            except json.JSONDecodeError as exc:
                raise SapCsvBuilderError(
                    "SAP_ACCOUNT_CODES_BY_RUT debe contener un objeto JSON válido."
                ) from exc
            if not isinstance(mapping, dict):
                raise SapCsvBuilderError("SAP_ACCOUNT_CODES_BY_RUT debe ser un objeto JSON.")
            key = self._normalizar_rut(empresa_rut)
            for rut, code in mapping.items():
                if self._normalizar_rut(str(rut)) == key and str(code).strip():
                    return str(code).strip()

        if empresa_nombre:
            self.logger.warning(
                f"No hay una cuenta SAP fija para la empresa '{empresa_nombre}'. "
                "Se aplicará la configuración heredada por RUT o la cuenta predeterminada."
            )
        elif empresa_rut:
            self.logger.warning(
                f"No hay una cuenta SAP específica configurada para el RUT {empresa_rut}; "
                f"se utilizará SAP_ACCOUNT_CODE={codigo_default}."
            )
        return codigo_default

    @staticmethod
    def _normalizar_rut(rut: str) -> str:
        return re.sub(r"[^0-9Kk]", "", rut or "").upper()

    def _leer_libro(self, path: Path) -> List[Tuple[str, List[List[Any]]]]:
                                                                       
        try:
            with path.open("rb") as fh:
                firma = fh.read(8)
        except OSError as exc:
            raise SapCsvBuilderError(f"No se pudo leer {path}: {exc}") from exc

        es_ooxml = firma[:2] == b"PK"
        if path.suffix.lower() == ".xlsx" or es_ooxml:
            try:
                source = BytesIO(path.read_bytes()) if es_ooxml and path.suffix.lower() == ".xls" else path
                wb = load_workbook(source, data_only=True, read_only=True)
            except Exception as exc:
                raise SapCsvBuilderError(
                    f"No se pudo abrir la cartola como Excel .xlsx ({path.name}): {exc}"
                ) from exc
            try:
                return [
                    (ws.title, [list(row) for row in ws.iter_rows(values_only=True)])
                    for ws in wb.worksheets
                ]
            finally:
                wb.close()

        if path.suffix.lower() != ".xls":
            raise SapCsvBuilderError(
                f"Formato no admitido para {path.name}. Se esperaba un archivo .xls o .xlsx."
            )

        try:
            import xlrd
        except ImportError as exc:
            raise SapCsvBuilderError(
                "Para leer cartolas .xls debes instalar xlrd. Ejecuta: "
                "python -m pip install -r requirements.txt"
            ) from exc

        try:
            book = xlrd.open_workbook(str(path), on_demand=True)
            resultado: List[Tuple[str, List[List[Any]]]] = []
            for sheet in book.sheets():
                rows: List[List[Any]] = []
                for row_idx in range(sheet.nrows):
                    values: List[Any] = []
                    for cell in sheet.row(row_idx):
                        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            values.append(None)
                        elif cell.ctype == xlrd.XL_CELL_DATE:
                            values.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                        else:
                            values.append(cell.value)
                    rows.append(values)
                resultado.append((sheet.name, rows))
            book.release_resources()
            return resultado
        except Exception as exc:
            raise SapCsvBuilderError(f"No se pudo abrir la cartola .xls ({path.name}): {exc}") from exc

    def _buscar_movimientos(
        self, hojas: Sequence[Tuple[str, List[List[Any]]]], nombre_archivo: str
    ) -> Tuple[List[Movimiento], str, int]:
        hojas_sin_encabezado: List[str] = []
        hojas_sin_encabezado_con_datos: List[str] = []
        hojas_con_filas_no_interpretables: List[str] = []
        hoja_vacia: Optional[Tuple[List[Movimiento], str, int]] = None

        for nombre_hoja, filas in hojas:
            encabezado = self._encontrar_encabezado(filas)
            if encabezado is None:
                hojas_sin_encabezado.append(nombre_hoja)
                if any(self._texto(value) for row in filas for value in row):
                    hojas_sin_encabezado_con_datos.append(nombre_hoja)
                continue

            fila_idx, mapa = encabezado
            movimientos: List[Movimiento] = []
            filas_con_contenido = 0

            for valores in filas[fila_idx + 1:]:
                # Una fila completamente vacía no representa un movimiento.
                if not any(self._texto(value) for value in valores):
                    continue
                filas_con_contenido += 1

                fecha = self._parsear_fecha(self._celda(valores, mapa.get("fecha")))
                if fecha is None:
                    # No se clasifica como "sin movimientos" una hoja que sí tiene
                    # datos, pero cuyas fechas no pudieron interpretarse.
                    continue

                descripcion = self._texto(self._celda(valores, mapa.get("descripcion")))
                nro_docto = self._texto(self._celda(valores, mapa.get("nro_docto")))
                cargos = self._formatear_monto(self._celda(valores, mapa.get("cargos")))
                abonos = self._formatear_monto(self._celda(valores, mapa.get("abonos")))
                if not any((descripcion, nro_docto, cargos, abonos)):
                    continue
                movimientos.append(Movimiento(fecha, descripcion, nro_docto, cargos, abonos))

            if movimientos:
                return movimientos, nombre_hoja, fila_idx + 1

            if filas_con_contenido == 0 and hoja_vacia is None:
                hoja_vacia = ([], nombre_hoja, fila_idx + 1)
            elif filas_con_contenido > 0:
                hojas_con_filas_no_interpretables.append(nombre_hoja)

        if hojas_con_filas_no_interpretables:
            hojas_txt = ", ".join(hojas_con_filas_no_interpretables)
            raise SapCsvBuilderError(
                f"Se reconoció el encabezado de movimientos en {nombre_archivo}, pero la(s) "
                f"hoja(s) {hojas_txt} contiene(n) filas con datos que no pudieron convertirse "
                "en movimientos. No se registrará como una cartola sin movimientos."
            )

        if hoja_vacia is not None and not hojas_sin_encabezado_con_datos:
            return hoja_vacia
        if hoja_vacia is not None and hojas_sin_encabezado_con_datos:
            otras = ", ".join(hojas_sin_encabezado_con_datos)
            raise SapCsvBuilderError(
                f"La hoja de movimientos de {nombre_archivo} está vacía, pero existen "
                f"otras hojas con datos no reconocidos ({otras}). No se registrará como "
                "una cartola sin movimientos."
            )

        hojas_txt = ", ".join(hojas_sin_encabezado) or "ninguna"
        raise SapCsvBuilderError(
            f"No se encontró una tabla de movimientos válida en {nombre_archivo}. "
            f"Hojas revisadas sin encabezado reconocible: {hojas_txt}."
        )

    @classmethod
    def _encontrar_encabezado(cls, filas: Sequence[Sequence[Any]]) -> Optional[Tuple[int, Dict[str, int]]]:
        for row_idx, row in enumerate(filas[:200]):
            normalizados = [cls._normalizar_texto(v) for v in row]
            mapa: Dict[str, int] = {}
            for campo, sinonimos in SINONIMOS.items():
                for idx, valor in enumerate(normalizados):
                    if any(valor == s or valor.startswith(s + " ") for s in sinonimos):
                        mapa[campo] = idx
                        break
            if "fecha" in mapa and "descripcion" in mapa and ("cargos" in mapa or "abonos" in mapa):
                return row_idx, mapa
        return None

    @staticmethod
    def _normalizar_texto(value: Any) -> str:
        text = "" if value is None else str(value).strip().lower()
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
        text = re.sub(r"[^a-z0-9]+", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _celda(row: Sequence[Any], index: Optional[int]) -> Any:
        if index is None or index < 0 or index >= len(row):
            return None
        return row[index]

    @staticmethod
    def _texto(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, (datetime, date)):
            return value.strftime("%d/%m/%Y")
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value).strip()

    @staticmethod
    def _formatear_monto(value: Any) -> str:
        if value is None or value == "":
            return ""
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            if value.is_integer():
                return str(int(value))
            return format(value, ".15g")
        text = str(value).strip().replace("$", "").replace("\u00a0", "").replace(" ", "")
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", text):
            return text.replace(".", "")
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d+", text):
            return text.replace(".", "").replace(",", ".")
        if re.fullmatch(r"-?\d+,\d+", text):
            return text.replace(",", ".")
        return text

    @staticmethod
    def _parsear_fecha(value: Any) -> Optional[date]:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, (int, float)):
            if 20000 <= value <= 80000:
                return (datetime(1899, 12, 30) + timedelta(days=float(value))).date()
            return None
        text = str(value).strip()
        if not text:
            return None
        patterns = (
            (r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:\s.*)?$", (1, 2, 3)),
            (r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?:\s.*)?$", (3, 2, 1)),
        )
        try:
            match = re.match(patterns[0][0], text)
            if match:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            match = re.match(patterns[1][0], text)
            if match:
                day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
                if year < 100:
                    year += 2000
                return date(year, month, day)
        except ValueError:
            return None
        return None

    def _fecha_sap(self, value: date) -> str:
        formatos = {
            "YYYYMMDD": "%Y%m%d",
            "DDMMAAAA": "%d%m%Y",
            "DDMMYYYY": "%d%m%Y",
            "DD/MM/YYYY": "%d/%m/%Y",
        }
        formato = formatos.get(self.date_format)
        if not formato:
            raise SapCsvBuilderError(
                "SAP_DUE_DATE_FORMAT debe ser YYYYMMDD, DDMMAAAA o DD/MM/YYYY."
            )
        return value.strftime(formato)

    def _escribir_csv(
        self,
        output_path: Path,
        movimientos: Sequence[Movimiento],
        codigo_cuenta: str,
    ) -> None:
        try:
            with output_path.open("w", encoding=self.csv_encoding, newline="") as fh:
                writer = csv.writer(
                    fh,
                    delimiter=";",
                    quotechar='"',
                    quoting=csv.QUOTE_MINIMAL,
                    lineterminator="\r\n",
                )
                writer.writerow(ENCABEZADO_COMPLETO)
                writer.writerow(ENCABEZADO_CORTO)
                for index, mov in enumerate(movimientos, start=1):
                    writer.writerow([
                        f"{index:03d}",
                        codigo_cuenta,
                        mov.nro_docto,
                        self._fecha_sap(mov.fecha),
                        mov.descripcion,
                        mov.cargos,
                        mov.abonos,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                    ])
        except (OSError, UnicodeEncodeError, LookupError) as exc:
            raise SapCsvBuilderError(
                f"No se pudo guardar el archivo SAP {output_path} "
                f"con codificación {self.csv_encoding}: {exc}"
            ) from exc
