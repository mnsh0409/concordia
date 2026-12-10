@echo off
rem Recording run A: fetch sources and run the reader agents for all three missions.
rem Usage: record_read.bat [path to .env holding OPENAI_API_KEY]
cd /d %~dp0
set DOTENV=%~1
if "%DOTENV%"=="" set DOTENV=%~dp0.env
if not exist "%DOTENV%" (
  echo No key file at "%DOTENV%". Pass the path of a .env file holding OPENAI_API_KEY.
  exit /b 1
)
python -m concordia doctor --dotenv "%DOTENV%"
if not exist data\sources.jsonl python -m concordia fetch
if not exist missions\calendar\data\sources.jsonl python -m concordia --mission calendar fetch
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend openai --stages read --dotenv "%DOTENV%"
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend ollama --stages read
echo.
echo Recording run A finished.
