@echo off
rem Live demonstration: fetch the conference pages again and run every stage on a copy of the
rem calendar mission in live\, so the recorded runs in missions\calendar stay as they are, then
rem build an inspector for the new run (live\concordia_inspector_live.html).
rem Usage: refetch_calendar.bat ollama                    (the local model)
rem        refetch_calendar.bat openai [path to .env holding OPENAI_API_KEY]
rem The first call copies the mission (sources, ccf-deadlines data, references, recorded calls) to
rem live\missions\calendar. To add a conference, add its entry to live\missions\calendar\mission.json
rem (id, title, type "edition", full_name, acronym, year, official URLs) and run the script again.
rem Calls whose input did not change are replayed from the copied cache.
setlocal
cd /d "%~dp0"
set "BACKEND=%~1"
if "%BACKEND%"=="" set "BACKEND=ollama"
if /i not "%BACKEND%"=="ollama" if /i not "%BACKEND%"=="openai" (
  echo Usage: refetch_calendar.bat ollama ^| openai [path to .env holding OPENAI_API_KEY]
  exit /b 1
)
set "DOTENV=%~2"
if "%DOTENV%"=="" set "DOTENV=%~dp0.env"
if /i "%BACKEND%"=="openai" if not defined OPENAI_API_KEY if not exist "%DOTENV%" (
  echo No key file at "%DOTENV%". Pass the path of a .env file holding OPENAI_API_KEY.
  exit /b 1
)
if not exist live\missions\calendar\mission.json (
  robocopy missions\calendar live\missions\calendar /E /XD runs /NFL /NDL /NJH /NJS /NP >nul
)
if not exist live\missions\calendar\mission.json (
  echo Could not copy missions\calendar to live\missions\calendar.
  exit /b 1
)
set "PYTHONPATH=%~dp0"
cd /d "%~dp0live"
python -m concordia --mission calendar fetch || goto fail
findstr /c:":official" missions\calendar\data\sources.jsonl >nul || goto nopages
if /i "%BACKEND%"=="openai" (
  python -m concordia --mission calendar run --backend openai --dotenv "%DOTENV%" || goto fail
) else (
  python -m concordia --mission calendar run --backend ollama || goto fail
)
python -m concordia export --out inspector\data\bundle.json || goto fail
python "%~dp0tools\build_inspector.py" --template "%~dp0inspector\index.html" --bundle inspector\data\bundle.json --out concordia_inspector_live.html || goto fail
echo.
echo Live run finished. Open live\concordia_inspector_live.html
goto :eof
:nopages
echo No official call page could be fetched: check the network, then run the script again.
:fail
echo A step failed. The recorded runs in missions\calendar are unchanged.
exit /b 1
