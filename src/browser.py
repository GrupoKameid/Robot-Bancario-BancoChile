from __future__ import annotations

import os
import re
import subprocess

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from .config import Config


class BrowserError(RuntimeError):
    pass


class Browser:
    def __init__(self, config: Config) -> None:
        self.config = config

    @staticmethod
    def _read_version(executable_path: str, label: str) -> str:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [executable_path, "--version"],
                check=True,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=15,
                creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BrowserError(
                f"No se pudo consultar la versión de {label}: {exc}"
            ) from exc

        output = f"{result.stdout}\n{result.stderr}".strip()
        match = re.search(r"\b(\d+\.\d+\.\d+\.\d+)\b", output)
        if not match:
            raise BrowserError(
                f"No se pudo identificar la versión de {label}. "
                f"Respuesta del ejecutable: {output or 'sin respuesta'}"
            )
        return match.group(1)

    def _validate_browser_binaries(self) -> tuple[str, str]:
        chromium_path = os.path.expandvars(
            str(self.config.get("chromium_path") or "").strip()
        )
        chromedriver_path = os.path.expandvars(
            str(self.config.get("chromedriver_path") or "").strip()
        )

        if not chromium_path:
            raise BrowserError(
                "CHROMIUM_PATH no está configurado. Indica la ruta de "
                "chrome.exe de Chrome for Testing en el archivo .env."
            )
        if not os.path.isfile(chromium_path):
            raise BrowserError(
                f"No se encontró Chrome for Testing en {chromium_path}. "
                "Revisa CHROMIUM_PATH."
            )

        if not chromedriver_path:
            raise BrowserError(
                "WEBDRIVER_CHROME_DRIVER no está configurado. Indica la ruta "
                "de chromedriver.exe correspondiente a Chrome for Testing."
            )
        if not os.path.isfile(chromedriver_path):
            raise BrowserError(
                f"No se encontró ChromeDriver en {chromedriver_path}. "
                "Revisa WEBDRIVER_CHROME_DRIVER."
            )

        browser_version = self._read_version(
            chromium_path,
            "Chrome for Testing",
        )
        driver_version = self._read_version(
            chromedriver_path,
            "ChromeDriver",
        )

        if browser_version != driver_version:
            raise BrowserError(
                "Las versiones de Chrome for Testing y ChromeDriver no coinciden: "
                f"Chrome for Testing={browser_version}, "
                f"ChromeDriver={driver_version}. Descarga ambos componentes "
                "con exactamente la misma versión."
            )

        return chromium_path, chromedriver_path

    def start(
        self,
        profile_dir: str | None = None,
        headless: bool | None = None,
    ) -> "webdriver.Chrome":
        chromium_path, chromedriver_path = self._validate_browser_binaries()

        download_dir = str(self.config.get("download_dir"))

        options = ChromeOptions()
        options.binary_location = chromium_path

        args = [
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-popup-blocking",
            (
                f"--window-size="
                f"{self.config.get('window_width')},"
                f"{self.config.get('window_height')}"
            ),
            "--lang=es-CL",
        ]

        chrome_profile_dir = str(
            profile_dir or self.config.get("chrome_profile_dir")
        )
        os.makedirs(chrome_profile_dir, exist_ok=True)
        args.append(f"--user-data-dir={chrome_profile_dir}")
        args.append("--profile-directory=Default")
        args.append("--disable-blink-features=AutomationControlled")

        options.add_experimental_option(
            "excludeSwitches",
            ["enable-automation"],
        )
        options.add_experimental_option(
            "useAutomationExtension",
            False,
        )

        efectivo_headless = (
            self.config.get("headless") if headless is None else headless
        )
        if efectivo_headless:
            args.append("--headless=new")

        for arg in args:
            options.add_argument(arg)

        options.add_experimental_option(
            "prefs",
            {
                "download.default_directory": download_dir,
                "download.prompt_for_download": False,
                "download.directory_upgrade": True,
                "plugins.always_open_pdf_externally": True,
                "safebrowsing.enabled": True,
            },
        )

        service = ChromeService(executable_path=chromedriver_path)
        driver = webdriver.Chrome(
            service=service,
            options=options,
        )

        try:
            driver.execute_cdp_cmd(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow",
                    "downloadPath": os.path.abspath(download_dir),
                    "eventsEnabled": True,
                },
            )
        except WebDriverException:
            try:
                driver.execute_cdp_cmd(
                    "Page.setDownloadBehavior",
                    {
                        "behavior": "allow",
                        "downloadPath": os.path.abspath(download_dir),
                    },
                )
            except WebDriverException:
                pass

        driver.set_page_load_timeout(int(self.config.get("page_timeout")))
        driver.implicitly_wait(0)

        return driver
