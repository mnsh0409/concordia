@echo off
rem Recording run B: re-fetch and re-read the calendar (fixed EDBT, ICDT, SIGIR and PAKDD pages; WikiCFP
rem searched over all years), then run the gate, the reconciler and the writers for every mission
rem with both backends. Run it after record_read.bat has finished.
rem Usage: record_stage_b.bat [path to .env holding OPENAI_API_KEY]
cd /d %~dp0
set DOTENV=%~1
if "%DOTENV%"=="" set DOTENV=%~dp0.env
if not exist "%DOTENV%" (
  echo No key file at "%DOTENV%". Pass the path of a .env file holding OPENAI_API_KEY.
  exit /b 1
)
python -m concordia --mission calendar fetch
python -m concordia --mission calendar run --backend openai --stages read --dotenv "%DOTENV%"
python -m concordia --mission calendar run --backend ollama --stages read
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend openai --stages gate,reconcile,write --dotenv "%DOTENV%"
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend ollama --stages gate,reconcile,write
echo.
echo Recording run B finished.
