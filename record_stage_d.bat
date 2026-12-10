@echo off
rem Recording run D: two source fixes from the pre-submission audit, then the affected missions again.
rem 1. Extract the German Lyon and Paris articles again from the revisions already recorded. The fixed
rem    extractor pairs an infobox label cell and value cell of two lines each line by line, so the
rem    commune's area and population are no longer labeled "Aire urbaine".
rem 2. Fetch ICDT 2027 again. WikiCFP's only "ICDT 2027" is the Conference on Digital Telecommunications;
rem    the fetcher now rejects a WikiCFP page whose full name is another conference's.
rem 3. Run every stage of the Wikipedia and calendar missions with both backends. The cache replays every
rem    call whose input did not change, so only the readers, reconciler and writers that see new input
rem    call a model.
rem Usage: record_stage_d.bat [path to .env holding OPENAI_API_KEY]
cd /d %~dp0
set DOTENV=%~1
if "%DOTENV%"=="" set DOTENV=%~dp0.env
if not exist "%DOTENV%" (
  echo No key file at "%DOTENV%". Pass the path of a .env file holding OPENAI_API_KEY.
  exit /b 1
)
python -m concordia refetch lyon:de paris:de || goto fail
python -m concordia --mission calendar fetch --only icdt27 || goto fail
for %%m in (wikipedia calendar) do python -m concordia --mission %%m run --backend openai --dotenv "%DOTENV%"
for %%m in (wikipedia calendar) do python -m concordia --mission %%m run --backend ollama
echo.
echo Recording run D finished.
goto :eof
:fail
echo A fetch failed, so no stage was run. Check the network and run the script again.
