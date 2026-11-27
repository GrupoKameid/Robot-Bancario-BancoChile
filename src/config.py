from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Union

from dotenv import load_dotenv

class ConfigError(RuntimeError):
    pass

class Config:
    def __init__(self, data: Dict[str, Any]) -> None:
        self._data = data

    @classmethod
    def load(cls, root: Union[str, Path]) -> "Config":
        root = Path(root).resolve()
        env_file = root / ".env"
        if env_file.is_file():
            load_dotenv(env_file, override=False)

        carga_data_template = cls._path(
            root,
            os.getenv("RDP_CARGA_DATA_TEMPLATE") or "./assets/rdp/carga_data.png",
        )
        if not Path(carga_data_template).is_file():
            raise ConfigError(
                "No existe la plantilla de CARGA DATA: "
                f"{carga_data_template}. Revisa RDP_CARGA_DATA_TEMPLATE."
            )

        data: Dict[str, Any] = {
            "root": str(root),
            "chromium_path": os.getenv("CHROMIUM_PATH", "").strip(),
            "chromedriver_path": os.getenv("WEBDRIVER_CHROME_DRIVER", "").strip(),
            "chrome_profile_dir": cls._path(
                root,
                os.getenv("BANCOCHILE_PROFILE_DIR") or "./output/chrome-profile-bancochile",
            ),
            "headless": cls._bool("HEADLESS", False),
            "window_width": cls._int("WINDOW_WIDTH", 1440),
            "window_height": cls._int("WINDOW_HEIGHT", 1000),
            "page_timeout": cls._int("PAGE_TIMEOUT_SECONDS", 120),
            "output_dir": cls._path(root, os.getenv("OUTPUT_DIR") or "./output"),
            "download_dir": cls._path(root, os.getenv("DOWNLOAD_DIR") or "./output/cartolas"),
            "log_dir": cls._path(root, os.getenv("LOG_DIR") or "./logs"),
            "rdp_enabled": cls._bool("RDP_ENABLED", True),
            "rdp_host": os.getenv("RDP_HOST", "").strip(),
            "rdp_port": cls._int("RDP_PORT", 3389),
            "rdp_user": os.getenv("RDP_USER", "").strip(),
            "rdp_password": os.getenv("RDP_PASSWORD", ""),
            "rdp_domain": os.getenv("RDP_DOMAIN", "").strip(),
            "rdp_width": cls._int("RDP_WIDTH", 1600),
            "rdp_height": cls._int("RDP_HEIGHT", 900),
            "rdp_fullscreen": cls._bool("RDP_FULLSCREEN", True),
            "rdp_admin": cls._bool("RDP_ADMIN", False),
            "rdp_desktop_ready_seconds": cls._float("RDP_DESKTOP_READY_SECONDS", 10.0),
            "carga_data_icon_template": carga_data_template,
            "carga_data_wait_timeout": cls._int("RDP_CARGA_DATA_WAIT_SECONDS", 60),
            "carga_data_confidence": cls._float("RDP_CARGA_DATA_CONFIDENCE", 0.88),
            "carga_data_double_click": cls._bool("RDP_CARGA_DATA_DOUBLE_CLICK", True),
            "carga_data_post_click_seconds": cls._float(
                "RDP_CARGA_DATA_POST_CLICK_SECONDS", 0.5
            ),
            "onedrive_local_sync_dir": os.path.expandvars(os.getenv("ONEDRIVE_LOCAL_SYNC_DIR", "").strip()),
            "onedrive_cartolas_backup_dir": os.path.expandvars(
                os.getenv("ONEDRIVE_CARTOLAS_BACKUP_DIR", "").strip()
            ),
            "onedrive_control_dir_name": os.getenv("ONEDRIVE_CONTROL_DIR_NAME", "scraper-control").strip() or "scraper-control",
            "onedrive_sync_timeout": cls._int("ONEDRIVE_SYNC_TIMEOUT_SECONDS", 300),
            "rdp_remote_csv_path": os.getenv("RDP_REMOTE_CSV_PATH", "").strip(),
            "rdp_visual_poll_seconds": max(
                0.12, cls._float("RDP_VISUAL_POLL_SECONDS", 0.15)
            ),
            "rdp_visual_crash_confidence": cls._float(
                "RDP_VISUAL_CRASH_CONFIDENCE", 0.62
            ),
            "dtw_exe_path": os.getenv(
                "DTW_EXE_PATH",
                r"C:\Program Files\SAP\Data Transfer Workbench\DTW.exe",
            ).strip(),
            "dtw_xml_path": os.getenv("DTW_XML_PATH", r"C:\Users\dsepulveda\3.xml").strip(),
            "dtw_mdb_path": os.getenv(
                "DTW_MDB_PATH",
                r"C:\ProgramData\SAP\SAP Business One\Log\Data Transfer Workbench\manager\dtw.mdb",
            ).strip(),
            "dtw_server": os.getenv("DTW_SERVER", "NDB@hanab1:30013").strip(),
            "dtw_company_db": os.getenv("DTW_COMPANY_DB", "ZKMEID_ONFIELD_E4").strip(),
            "dtw_sap_user": os.getenv("DTW_SAP_USER", "manager").strip(),
            "dtw_import_wait_timeout": cls._int("DTW_IMPORT_WAIT_TIMEOUT_SECONDS", 900),
            "dtw_crash_dialog_watch_seconds": cls._int("DTW_CRASH_DIALOG_WATCH_SECONDS", 20),
        }

        for key in ("output_dir", "download_dir", "log_dir"):
            Path(data[key]).mkdir(parents=True, exist_ok=True)

        return cls(data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    @staticmethod
    def _path(root: Path, value: str) -> str:
        if not value:
            return str(root)
        path = Path(value)
        if path.is_absolute():
            return str(path)
        return str(root / value.strip("./\\"))

    @staticmethod
    def _bool(name: str, fallback: bool) -> bool:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return fallback
        return value.strip().lower() in ("1", "true", "yes", "on")

    @staticmethod
    def _int(name: str, fallback: int) -> int:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return fallback
        try:
            return max(1, int(value))
        except ValueError:
            return fallback

    @staticmethod
    def _nonnegative_int(name: str, fallback: int) -> int:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return fallback
        try:
            return max(0, int(value))
        except ValueError:
            return fallback

    @staticmethod
    def _float(name: str, fallback: float) -> float:
        value = os.getenv(name)
        if value is None or value.strip() == "":
            return fallback
        try:
            return max(0.0, float(value))
        except ValueError:
            return fallback
