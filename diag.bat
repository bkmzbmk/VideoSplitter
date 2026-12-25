@echo off
rem Writes a report about video files for diagnostics.
rem Usage: drag a folder (or a video file) onto diag.bat, or: diag.bat "I:\OGON"
setlocal EnableExtensions
cd /d "%~dp0"
set "FFPROBE=%~dp0ffmpeg\bin\ffprobe.exe"
if not exist "%FFPROBE%" set "FFPROBE=ffprobe"
set "TARGET=%~1"
if "%TARGET%"=="" set /p "TARGET=Folder or file: "
set "REPORT=%~dp0diag_report.txt"
echo VideoSplitter diagnostics > "%REPORT%"
if exist "%TARGET%\*" (
  for %%F in ("%TARGET%\*.ts" "%TARGET%\*.mp4" "%TARGET%\*.mkv" "%TARGET%\*.m2ts" "%TARGET%\*.mts" "%TARGET%\*.avi" "%TARGET%\*.mov") do call :one "%%~fF"
) else (
  call :one "%TARGET%"
)
echo.
echo Report saved: %REPORT%
pause
exit /b 0

:one
echo Processing %~nx1
>> "%REPORT%" echo.
>> "%REPORT%" echo ======================================================================
>> "%REPORT%" echo FILE: %~nx1
>> "%REPORT%" echo SIZE: %~z1
"%FFPROBE%" -v error -show_entries format=duration,size,bit_rate,format_name:stream=index,codec_type,codec_name,profile,width,height,field_order,avg_frame_rate,r_frame_rate,bit_rate,pix_fmt,sample_rate,channels -of default=nw=1 "%~1" >> "%REPORT%" 2>&1
>> "%REPORT%" echo --- first video frames (interlace flags):
"%FFPROBE%" -v error -select_streams v:0 -read_intervals "%%+#30" -show_entries frame=interlaced_frame,top_field_first,pict_type -of csv=p=0 "%~1" >> "%REPORT%" 2>&1
goto :eof
