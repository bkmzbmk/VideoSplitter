@echo off
rem VideoSplitter launcher: finds conda, creates a local environment (once), starts the GUI.
rem Usage: start.bat [video file]      start.bat reinstall   - recreate packages
rem Messages are in English on purpose: cmd.exe garbles Cyrillic in .bat files.
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
set "ENVDIR=%~dp0env"
set "READY=%ENVDIR%\videosplitter_env_v1.txt"
set "PYTHONNOUSERSITE=1"
set "PYTHONHOME="
set "PYTHONPATH="

if /i "%~1"=="reinstall" (
  if exist "%READY%" del "%READY%"
  shift
)
if exist "%READY%" goto run

if exist "%ENVDIR%\python.exe" goto packages
call :find_conda
if not defined CONDA_CMD goto no_conda
echo Found conda: %CONDA_CMD%
echo Creating the Python environment in "%ENVDIR%" (only once)...
call "%CONDA_CMD%" create -y -p "%ENVDIR%" --override-channels -c conda-forge python=3.12 pip
if errorlevel 1 goto env_failed
if not exist "%ENVDIR%\python.exe" goto env_failed

:packages
echo Installing packages...
"%ENVDIR%\python.exe" -m pip install --upgrade -r requirements.txt
if errorlevel 1 goto env_failed
echo ok> "%READY%"

:run
set "PATH=%ENVDIR%;%ENVDIR%\Library\bin;%ENVDIR%\Scripts;%PATH%"
if not exist "%~dp0ffmpeg\bin\ffmpeg.exe" (
  where ffmpeg >nul 2>nul || echo WARNING: ffmpeg not found. Put ffmpeg.exe and ffprobe.exe into "%~dp0ffmpeg\bin".
)
start "" "%ENVDIR%\pythonw.exe" "%~dp0main.py" %1
exit /b 0

:no_conda
echo.
echo Conda was not found. Install Miniforge or Anaconda and run start.bat again:
echo   https://conda-forge.org/download/
echo If conda is already installed, set CONDA_EXE to the full path of conda.exe
echo   (for example: set CONDA_EXE=C:\ProgramData\anaconda3\Scripts\conda.exe)
pause
exit /b 1

:env_failed
echo.
echo Could not create the environment. Check the Internet connection and run start.bat again.
pause
exit /b 1

:find_conda
set "CONDA_CMD="
if defined CONDA_EXE if exist "%CONDA_EXE%" set "CONDA_CMD=%CONDA_EXE%"
if defined CONDA_CMD goto :eof
for %%N in (conda.exe conda.bat) do if not defined CONDA_CMD if not "%%~$PATH:N"=="" set "CONDA_CMD=%%~$PATH:N"
if defined CONDA_CMD goto :eof
for %%R in ("%USERPROFILE%" "%LOCALAPPDATA%" "%ProgramData%" "%SystemDrive%" "%ProgramFiles%" "D:" "E:") do (
  for %%N in (miniforge3 anaconda3 miniconda3 mambaforge Anaconda Miniconda) do (
    if not defined CONDA_CMD if exist "%%~R\%%N\condabin\conda.bat" set "CONDA_CMD=%%~R\%%N\condabin\conda.bat"
  )
)
if defined CONDA_CMD goto :eof
if exist "%USERPROFILE%\.conda\environments.txt" for /f "usebackq delims=" %%P in ("%USERPROFILE%\.conda\environments.txt") do (
  if not defined CONDA_CMD if exist "%%P\condabin\conda.bat" set "CONDA_CMD=%%P\condabin\conda.bat"
)
if defined CONDA_CMD goto :eof
for %%H in (HKCU HKLM) do for /f "tokens=2,*" %%A in ('reg query "%%H\Software\Python\ContinuumAnalytics" /s /v "" 2^>nul ^| find "REG_SZ"') do (
  if not defined CONDA_CMD if exist "%%B\condabin\conda.bat" set "CONDA_CMD=%%B\condabin\conda.bat"
)
goto :eof
