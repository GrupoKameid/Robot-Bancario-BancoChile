@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "BASE=C:\Users\dsepulveda\OneDrive - Holding Grupo Kameid\Shortcuts\TI - CARTOLAS ELECTRONICAS"
set "CONTROL=%BASE%\scraper-control"
set "CSV=%BASE%\cartola.csv"
set "JOB=%CONTROL%\sap-dtw-job.txt"
set "EXPORT_DIR=%CONTROL%\dtw_log_export_tool"
set "EXPORT_VBS=%EXPORT_DIR%\export_dtw_run.vbs"
set "RUN_ID="
set "EXPECTED_HASH="
set "EXPECTED_RECORDS="
set "COMPANY_DB="
set "SERVER="
set "USERNAME="
set "MDB_PATH="
set "DTW_EXE="
set "XML_PATH="
set "EXPORT_HASH="
set "EXPORT_SIZE="
set "SCRIPT_SIZE="
set "SCRIPT_HASH="
set "ACTUAL_HASH="
set "BASELINE_LOG_ID="
set "DTW_EXIT_CODE=0"
if not exist "%CONTROL%" mkdir "%CONTROL%"
for /L %%I in (1,1,300) do (
    if exist "%JOB%" goto read_job
    timeout /t 1 /nobreak >nul
)
set "RUN_ID=NO_RUN_ID"
call :write_error "No llego sap-dtw-job.txt desde OneDrive."
exit /b 10
:read_job
for /f "usebackq delims=" %%A in ("%JOB%") do (
    if not defined RUN_ID (set "RUN_ID=%%A") else if not defined EXPECTED_HASH (set "EXPECTED_HASH=%%A") else if not defined EXPECTED_RECORDS (set "EXPECTED_RECORDS=%%A") else if not defined COMPANY_DB (set "COMPANY_DB=%%A") else if not defined SERVER (set "SERVER=%%A") else if not defined USERNAME (set "USERNAME=%%A") else if not defined MDB_PATH (set "MDB_PATH=%%A") else if not defined DTW_EXE (set "DTW_EXE=%%A") else if not defined XML_PATH (set "XML_PATH=%%A") else if not defined EXPORT_HASH (set "EXPORT_HASH=%%A") else if not defined EXPORT_SIZE (set "EXPORT_SIZE=%%A")
)
if not defined RUN_ID (set "RUN_ID=NO_RUN_ID"&call :write_error "Manifiesto sin RUN_ID."&exit /b 11)
if not defined EXPECTED_HASH (call :write_error "Manifiesto sin SHA-256."&exit /b 12)
if not defined EXPECTED_RECORDS (call :write_error "Manifiesto sin cantidad de movimientos."&exit /b 13)
if not defined COMPANY_DB (call :write_error "Manifiesto sin COMPANY_DB."&exit /b 14)
if not defined SERVER (call :write_error "Manifiesto sin SERVER."&exit /b 15)
if not defined USERNAME (call :write_error "Manifiesto sin USERNAME."&exit /b 16)
if not defined MDB_PATH (call :write_error "Manifiesto sin MDB_PATH."&exit /b 17)
if not defined DTW_EXE (call :write_error "Manifiesto sin DTW_EXE."&exit /b 18)
if not defined XML_PATH (call :write_error "Manifiesto sin XML_PATH."&exit /b 19)
if not defined EXPORT_HASH (call :write_error "Manifiesto sin SHA-256 del exportador."&exit /b 33)
if not defined EXPORT_SIZE (call :write_error "Manifiesto sin tamano del exportador."&exit /b 34)
if not exist "%CSV%" (call :write_error "No existe cartola.csv en la carpeta OneDrive remota."&exit /b 20)
if not exist "%DTW_EXE%" (call :write_error "No se encuentra DTW.exe: %DTW_EXE%"&exit /b 21)
if not exist "%XML_PATH%" (call :write_error "No se encuentra el XML de importacion: %XML_PATH%"&exit /b 22)
if not exist "%MDB_PATH%" (call :write_error "No se encuentra dtw.mdb: %MDB_PATH%"&exit /b 23)
set "DTW_PROCESS_FILE=%CONTROL%\sap-dtw-processes-%RUN_ID%.csv"
call :wait_dtw_idle 20
if errorlevel 1 exit /b 32
for /L %%I in (1,1,300) do (
    set "SCRIPT_SIZE=0"
    set "SCRIPT_HASH="
    if exist "%EXPORT_VBS%" (
        for %%F in ("%EXPORT_VBS%") do set "SCRIPT_SIZE=%%~zF"
        for /f %%H in ('certutil -hashfile "%EXPORT_VBS%" SHA256 ^| findstr /R /I "^[0-9a-f][0-9a-f]*$"') do set "SCRIPT_HASH=%%H"
        if "!SCRIPT_SIZE!"=="!EXPORT_SIZE!" if /I "!SCRIPT_HASH!"=="!EXPORT_HASH!" goto export_script_ready
    )
    timeout /t 1 /nobreak >nul
)
call :write_error "El exportador VBScript no llego completo o su SHA-256 no coincide."
exit /b 24
:export_script_ready
for /L %%I in (1,1,300) do (
    set "ACTUAL_HASH="
    for /f %%H in ('certutil -hashfile "%CSV%" SHA256 ^| findstr /R /I "^[0-9a-f][0-9a-f]*$"') do set "ACTUAL_HASH=%%H"
    if /I "!ACTUAL_HASH!"=="!EXPECTED_HASH!" goto hash_verified
    timeout /t 1 /nobreak >nul
)
call :write_error "SHA-256 remoto de cartola.csv no coincide. Esperado=!EXPECTED_HASH! Recibido=!ACTUAL_HASH!"
exit /b 25
:hash_verified
set "BASELINE_FILE=%CONTROL%\sap-dtw-baseline-%RUN_ID%.txt"
set "READY_FILE=%CONTROL%\sap-dtw-ready-%RUN_ID%.txt"
set "GO_FILE=%CONTROL%\sap-dtw-go-%RUN_ID%.txt"
set "RESULT_FILE=%CONTROL%\sap-dtw-result-%RUN_ID%.txt"
set "ERROR_FILE=%CONTROL%\sap-dtw-error-%RUN_ID%.txt"
cscript.exe //nologo "%EXPORT_VBS%" BASELINE "%RUN_ID%" "%CONTROL%" "%MDB_PATH%"
if errorlevel 1 (call :write_error "No se pudo consultar OLOG para capturar la linea base."&exit /b 26)
if not exist "%BASELINE_FILE%" (call :write_error "El exportador no creo la linea base OLOG."&exit /b 27)
for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"BASELINE_LOG_ID=" "%BASELINE_FILE%"') do set "BASELINE_LOG_ID=%%B"
if not defined BASELINE_LOG_ID (call :write_error "La linea base no contiene BASELINE_LOG_ID."&exit /b 28)
(
    echo RUN_ID=!RUN_ID!
    echo CSV_HASH=!EXPECTED_HASH!
    echo REMOTE_HASH=!ACTUAL_HASH!
    echo BASELINE_LOG_ID=!BASELINE_LOG_ID!
) > "%READY_FILE%.tmp"
move /Y "%READY_FILE%.tmp" "%READY_FILE%" >nul
for /L %%I in (1,1,300) do (
    if exist "%GO_FILE%" goto start_import
    timeout /t 1 /nobreak >nul
)
call :write_error "Python no autorizo el inicio despues de recibir la linea base OLOG."
exit /b 29
:start_import
timeout /t 1 /nobreak >nul
call :wait_dtw_idle 3
if errorlevel 1 exit /b 36
start "" /wait "%DTW_EXE%" -s "%XML_PATH%"
set "DTW_EXIT_CODE=%ERRORLEVEL%"
timeout /t 2 /nobreak >nul
set /a RESULT_ATTEMPTS=0
:query_result
if exist "%RESULT_FILE%" del /q "%RESULT_FILE%" >nul 2>&1
cscript.exe //nologo "%EXPORT_VBS%" RESULT "%RUN_ID%" "%CONTROL%" "%MDB_PATH%" "%BASELINE_LOG_ID%" "%COMPANY_DB%" "%SERVER%" "%USERNAME%" "%DTW_EXIT_CODE%"
if errorlevel 1 (call :write_error "No se pudo consultar OLOG/LOG1 despues de DTW; revisa dtw_export_details."&exit /b 30)
set "RESULT_STATE="
if exist "%RESULT_FILE%" for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"STATE=" "%RESULT_FILE%"') do set "RESULT_STATE=%%B"
if /I "!RESULT_STATE!"=="RESULT_READY" goto result_ready
set /a RESULT_ATTEMPTS+=1
if !RESULT_ATTEMPTS! GEQ 30 (
    call :write_error "No aparecio un nuevo LogID en OLOG despues de 60 segundos. Ultimo estado=!RESULT_STATE!."
    exit /b 31
)
if /I "!RESULT_STATE!"=="NO_NEW_LOG" (
    timeout /t 2 /nobreak >nul
    goto query_result
)
if not defined RESULT_STATE (
    timeout /t 2 /nobreak >nul
    goto query_result
)
call :write_error "El exportador devolvio un estado inesperado: !RESULT_STATE!."
exit /b 35
:result_ready
exit /b 0
:wait_dtw_idle
set "DTW_WAIT_MAX=%~1"
if not defined DTW_WAIT_MAX set "DTW_WAIT_MAX=20"
set /a DTW_WAITED=0
:wait_dtw_idle_loop
tasklist /FI "IMAGENAME eq DTW.exe" /FO CSV /NH > "%DTW_PROCESS_FILE%"
findstr /I /C:"DTW.exe" "%DTW_PROCESS_FILE%" >nul
if errorlevel 1 exit /b 0
if !DTW_WAITED! GEQ !DTW_WAIT_MAX! goto dtw_still_running
timeout /t 1 /nobreak >nul
set /a DTW_WAITED+=1
goto wait_dtw_idle_loop
:dtw_still_running
call :write_error "DTW.exe sigue abierto despues de !DTW_WAITED! segundos. No se forzara su cierre para evitar interrumpir una importacion activa."
echo PROCESOS_DTW= >> "%ERROR_FILE%"
type "%DTW_PROCESS_FILE%" >> "%ERROR_FILE%"
exit /b 1
:write_error
set "ERROR_TEXT=%~1"
set "ERROR_FILE=%CONTROL%\sap-dtw-error-%RUN_ID%.txt"
(
    echo RUN_ID=%RUN_ID%
    echo ERROR=%ERROR_TEXT%
) > "%ERROR_FILE%.tmp"
move /Y "%ERROR_FILE%.tmp" "%ERROR_FILE%" >nul
exit /b 1
