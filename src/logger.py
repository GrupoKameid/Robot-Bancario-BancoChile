                                               

                                     

                                                                        
                                                                    

                                                                        
                                                                         
                                                                    
                                        
                                                                          
   

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config

MAX_MESSAGE_LENGTH = 400
MAX_FILE_BYTES = 2_000_000
BACKUP_COUNT = 3

class Logger:
    def __init__(self, config: Config) -> None:
        self.config = config

    def info(self, message: str) -> None:
        self._write("INFO", message)

    def warning(self, message: str) -> None:
        self._write("WARN", message)

    def error(self, message: str) -> None:
        self._write("ERROR", message)

    def _write(self, level: str, message: str) -> None:
        message = self._clip(message)
        timestamp = datetime.now(ZoneInfo("America/Santiago")).strftime("%Y-%m-%d %H:%M:%S%z")
        line = f"[{timestamp}] [{level}] {message}"

        log_dir = Path(str(self.config.get("log_dir")))
        log_path = log_dir / "scraper.log"

        self._rotate_if_needed(log_path)

        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

        print(line)

    @staticmethod
    def _clip(message: str) -> str:
                                                                                 
        text = str(message).replace("\r", " ").replace("\n", " ")
        if len(text) <= MAX_MESSAGE_LENGTH:
            return text
        return f"{text[:MAX_MESSAGE_LENGTH]}… (truncado, {len(text)} caracteres)"

    @staticmethod
    def _rotate_if_needed(log_path: Path) -> None:
        try:
            if not log_path.exists() or log_path.stat().st_size < MAX_FILE_BYTES:
                return

            oldest = log_path.with_suffix(log_path.suffix + f".{BACKUP_COUNT}")
            if oldest.exists():
                os.remove(oldest)

            for index in range(BACKUP_COUNT - 1, 0, -1):
                src = log_path.with_suffix(log_path.suffix + f".{index}")
                dst = log_path.with_suffix(log_path.suffix + f".{index + 1}")
                if src.exists():
                    os.replace(src, dst)

            os.replace(log_path, log_path.with_suffix(log_path.suffix + ".1"))
        except OSError:
            pass
