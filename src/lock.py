                                                                                        

   

from __future__ import annotations

import os

from filelock import FileLock, Timeout

class LockError(RuntimeError):
    pass

class Lock:
    def __init__(self, file_path: str) -> None:
        self._file_path = file_path
        self._lock = FileLock(file_path)

    def acquire(self) -> None:
        directory = os.path.dirname(self._file_path) or "."
        os.makedirs(directory, exist_ok=True)
        try:
            self._lock.acquire(timeout=0)
        except Timeout as exc:
            raise LockError(
                "Ya existe otra ejecución del scraper. Se cancela para evitar sesiones/downloads simultáneos."
            ) from exc

    def release(self) -> None:
        if self._lock.is_locked:
            self._lock.release()
