@echo off
rem Recording run C: run every stage again after the last change to the Concordia memory view.
rem All calls the cache already holds are replayed; only fact sheets whose memory view changed
rem are written again. Run it after record_stage_b.bat has finished.
rem Usage: record_stage_c.bat [path to .env holding OPENAI_API_KEY]
cd /d %~dp0
set DOTENV=%~1
if "%DOTENV%"=="" set DOTENV=%~dp0.env
if not exist "%DOTENV%" (
  echo No key file at "%DOTENV%". Pass the path of a .env file holding OPENAI_API_KEY.
  exit /b 1
)
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend openai --stages gate,reconcile,write --dotenv "%DOTENV%"
for %%m in (wikipedia science calendar) do python -m concordia --mission %%m run --backend ollama --stages gate,reconcile,write
echo.
echo Recording run C finished.
