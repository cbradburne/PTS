@echo off
REM build.bat - compile and flash firmware with arduino-cli on Windows.
REM
REM   tools\build.bat hubeth              compile one target
REM   tools\build.bat flash hubeth        compile + upload, when one board is plugged in
REM   tools\build.bat flash hubeth COM13  the same, with the port named
REM   $env:SAT_NAME="Foyer"               and then flash sat: the satellite's name,
REM                                       12 letters at most, _ for a space
REM
REM That line is PowerShell's, which is what Windows Terminal and VS Code open.  In the
REM old Command Prompt it is   set SAT_NAME=Foyer   and PowerShell takes that one too,
REM without a word, and does nothing with it.
REM
REM It needs the Arduino CLI and two board packages: py tools\setup.py installs them.
REM
REM The Windows counterpart of build.sh, which is sh-only and will not run in
REM cmd.  The FQBNs below are copied from build.sh and MUST stay identical: a
REM board setting that differs between the two produces a different binary from
REM the same commit, which is exactly the kind of difference that is invisible
REM until something crashes and the ELF no longer matches.
REM
REM Every successful compile copies the .elf and .bin into
REM .build\keep\<target>-<commit>\ .  A crash backtrace can only be read against
REM the ELF of the build that was actually running, and the next compile
REM overwrites .build\<target>\ - so the kept copy, keyed by the commit it came
REM from, is the one that survives.
REM
REM The name goes through cmd, arduino-cli and gcc without quotes, whose escaping
REM differs at every one of them: esp32_satellite.ino puts them round it.
REM
REM The WiFi AP password does not go that way.  It is in
REM firmware\shared\ap_secret.h, which py tools\setup.py --password writes; every
REM target that raises an access point picks it up, on both build scripts, with no
REM quoting to get wrong.  ONE CATCH when that file is edited BY HAND, and it is
REM silent: arduino-cli reads the sketch's dependencies from the LAST build, so a
REM header that did not exist then does not trigger a rebuild - you would flash the
REM published placeholder and only find out when a phone will not join.  Clear the
REM target once then, as setup.py does by itself:
REM
REM     rmdir /s /q "%%OUT%%\<target>"
REM
REM build.sh does this automatically.

setlocal enabledelayedexpansion

REM Resolved to a full path, and arduino-cli is given an ABSOLUTE --build-path,
REM exactly as build.sh does.  A relative one is resolved against the working
REM directory - a difference from the sh script that buys nothing and is one
REM more thing to suspect when a link fails.
for %%i in ("%~dp0..") do set "REPO=%%~fi"
pushd "%REPO%" || (echo cannot find repo root & exit /b 1)
set "OUT=%REPO%\.build"

REM The computer's own arduino-cli, else the one tools\setup.py fetched.
set "PATH=%PATH%;%REPO%\tools\bin"
where arduino-cli >nul 2>&1
if errorlevel 1 (
    echo The Arduino CLI is not installed on this computer.  This installs it, and
    echo whatever else is missing:
    echo.
    echo     py tools\setup.py
    goto :fail
)

REM py is there however Python was installed; python only if it went onto the PATH.
set "PY=python"
where py >nul 2>&1
if not errorlevel 1 set "PY=py"

set "DO_FLASH="
set "TARGET=%~1"
set "PORT="
if /i "%~1"=="flash" (
    set "DO_FLASH=1"
    set "TARGET=%~2"
    set "PORT=%~3"
)

if "%TARGET%"=="" (
    echo usage: tools\build.bat ^<target^>
    echo        tools\build.bat flash ^<target^> [port]
    echo.
    echo targets: hub hubeth display amoled sat teensy teensyts4
    goto :fail
)

REM The names that two targets had until January 2027 still work.
if /i "%TARGET%"=="p4display" set "TARGET=display"
if /i "%TARGET%"=="teensyts3" set "TARGET=teensy"
if /i "%TARGET%"=="teensyts3-1" set "TARGET=teensy-1"
if /i "%TARGET%"=="teensyts3-2" set "TARGET=teensy-2"

REM teensy-1, teensyts4-2 and so on: a Teensy's firmware runs only from where it was
REM linked for, and wireless updates go to two places of their own in its memory
REM (firmware\shared\fw_places.h).  The PC app builds and sends these.
set "PLACE="
set "BASE=%TARGET%"
for %%t in (teensy teensyts4) do for %%p in (1 2) do if /i "%TARGET%"=="%%t-%%p" (
    set "PLACE=%%p"
    set "BASE=%%t"
)
if defined DO_FLASH if defined PLACE (
    echo %TARGET% is for a wireless update: the PC app builds it and sends it.
    echo By cable:  tools\build.bat flash %BASE% ^<port^>
    goto :fail
)

call :resolve "%BASE%"
if "%FQBN%"=="" (
    echo unknown target: %TARGET%
    goto :fail
)

if /i "%TARGET%"=="sat" if not "%SAT_NAME%"=="" if not "%SAT_NAME: =%"=="%SAT_NAME%" (
    echo SAT_NAME must not contain spaces.  Use _ for a space:
    echo   in PowerShell          $env:SAT_NAME="Concert_Hall"
    echo   in the Command Prompt  set SAT_NAME=Concert_Hall
    goto :fail
)

REM Linked for its place.  The core's postbuild.1 hands every build to the Teensy
REM Loader, whose next press of the board's button would flash it: not this one.
set EXTRA=
if /i "%TARGET%"=="sat" if not "%SAT_NAME%"=="" set EXTRA=--build-property "compiler.cpp.extra_flags=-DSAT_NAME_PLAIN=%SAT_NAME%"
if defined PLACE set EXTRA=--build-property "build.flags.ldspecs=-Wl,--defsym=FW_PLACE=%PLACE% \"-T{build.source.path}/../shared/teensy41_place.ld\"" --build-property "recipe.hooks.postbuild.1.pattern="

echo -- %TARGET%  %FQBN%
arduino-cli compile --fqbn %FQBN% --libraries "%REPO%\libraries" --build-path "%OUT%\%TARGET%" --warnings default %EXTRA% "%REPO%\%SKETCH%"
if errorlevel 1 (
    echo.
    echo COMPILE FAILED: %TARGET%
    echo.
    echo If that was "undefined reference to app_main" or "to millis", the core
    echo archive is missing from the link - a stale build cache, not your sketch.
    echo Clear both caches and run this again:
    echo.
    echo     arduino-cli cache clean
    echo     rmdir /s /q "%OUT%\%TARGET%"
    goto :fail
)

REM What a Teensy does first at every start, only a cable can mend.  So those
REM instructions are run here before they go onto one.
set "START="
if /i "%TARGET%"=="teensy" set "START=1"
if /i "%TARGET%"=="teensyts4" set "START=1"
if defined START (
    %PY% -c "" >nul 2>&1
    if errorlevel 1 (
        echo    start  not checked: python is not installed
    ) else (
        %PY% "%REPO%\tools\check_teensy_start.py" "%OUT%\%TARGET%"
        if errorlevel 1 goto :fail
    )
)

REM ---- preserve the ELF, keyed by the commit it was built from --------------
REM Keyed by commit rather than a timestamp because this machine tracks GitHub:
REM the commit is what identifies which source produced the binary, and it is
REM the thing worth quoting when reporting a crash.  A dirty tree reuses the
REM parent commit's name, so commit before flashing if you have edited anything.
set "SHA=nogit"
for /f "delims=" %%i in ('git rev-parse --short HEAD 2^>nul') do set "SHA=%%i"
set "KEEP=%OUT%\keep\%TARGET%-%SHA%"
if not exist "%KEEP%" mkdir "%KEEP%"
copy /y "%OUT%\%TARGET%\%SKETCHNAME%.elf" "%KEEP%\" >nul 2>&1
copy /y "%OUT%\%TARGET%\%SKETCHNAME%.bin" "%KEEP%\" >nul 2>&1
echo    kept ELF + bin in %KEEP%

REM A password nobody sees until a phone fails to join is worth one line here.
if exist "%REPO%\firmware\shared\ap_secret.h" (
    echo    AP password from firmware\shared\ap_secret.h
) else (
    echo    AP password NOT SET - using the published placeholder "changeme123"
    echo           set your own:  py tools\setup.py --password
)

if not defined DO_FLASH goto :done

REM With one board plugged in, its port is found by itself.
if "%PORT%"=="" for /f "delims=" %%p in ('%PY% "%REPO%\tools\find_port.py" %TARGET%') do set "PORT=%%p"
if "%PORT%"=="" (
    echo.
    echo no port given.  Attached boards:
    arduino-cli board list
    echo.
    echo     tools\build.bat flash %TARGET% COM13
    goto :fail
)

echo -- uploading to %PORT%
arduino-cli upload --fqbn %FQBN% --input-dir "%OUT%\%TARGET%" -p "%PORT%" "%REPO%\%SKETCH%"
if errorlevel 1 (
    echo UPLOAD FAILED - is the PC app or a serial monitor holding %PORT%?
    goto :fail
)

echo.
echo Flashed.  To watch it boot:
echo     arduino-cli monitor -p %PORT% -c baudrate=%BAUD%

:done
popd
endlocal
exit /b 0

:fail
popd
endlocal
exit /b 1

REM ---------------------------------------------------------------------------
:resolve
set "FQBN="
set "SKETCH="
set "SKETCHNAME="
REM The baud rate a board logs at, for the "watch it boot" line.
set "BAUD=921600"
REM The XIAO ESP32S3 builds the same hub firmware as hubeth, WiFi-only.  Its
REM CDCOnBoot keys are the reverse of the generic S3's: "default" is ENABLED.
if /i "%~1"=="hub" (
    set "FQBN=esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default,PartitionScheme=default_8MB,FlashSize=8M"
    set "SKETCH=firmware\esp32_hub_eth"
    set "SKETCHNAME=esp32_hub_eth.ino"
)
if /i "%~1"=="hubeth" (
    set "FQBN=esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=disabled"
    set "SKETCH=firmware\esp32_hub_eth"
    set "SKETCHNAME=esp32_hub_eth.ino"
)
if /i "%~1"=="amoled" (
    set "FQBN=esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=opi"
    set "SKETCH=firmware\esp_mount_amoled175"
    set "SKETCHNAME=esp_mount_amoled175.ino"
)
if /i "%~1"=="sat" (
    set "FQBN=esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=disabled"
    set "SKETCH=firmware\esp32_satellite"
    set "SKETCHNAME=esp32_satellite.ino"
)
REM The mount, on TeensyStep 3.  firmware\teensy41_mount_ts3\README.md.
if /i "%~1"=="teensy" (
    set "FQBN=teensy:avr:teensy41:usb=serial,speed=600,opt=o2std"
    set "SKETCH=firmware\teensy41_mount_ts3"
    set "SKETCHNAME=teensy41_mount_ts3.ino"
)
REM The same mount on our TeensyStep4, the older one.
if /i "%~1"=="teensyts4" (
    set "FQBN=teensy:avr:teensy41:usb=serial,speed=600,opt=o2std"
    set "SKETCH=firmware\teensy41_mount"
    set "SKETCHNAME=teensy41_mount.ino"
)
REM The P4 hub display (Waveshare ESP32-P4-WIFI6-Touch-LCD-7B).  Built for v3.x
REM chips, as the first board is; for a P4 older than v3.00 first
REM   $env:CHIP="prev3"     (in the old Command Prompt: set CHIP=prev3)
REM The flasher does not check: the wrong build flashes, then restarts endlessly.
REM Its log is on the "UART" Type-C at 115200.
if /i "%~1"=="display" (
    set "FQBN=esp32:esp32:esp32p4:ChipVariant=postv3,PSRAM=enabled,FlashSize=32M,PartitionScheme=app5M_fat24M_32MB,USBMode=hwcdc,CDCOnBoot=default"
    if /i "%CHIP%"=="prev3" set "FQBN=esp32:esp32:esp32p4:ChipVariant=prev3,PSRAM=enabled,FlashSize=32M,PartitionScheme=app5M_fat24M_32MB,USBMode=hwcdc,CDCOnBoot=default"
    set "SKETCH=firmware\esp32_display_p4"
    set "SKETCHNAME=esp32_display_p4.ino"
    set "BAUD=115200"
)
exit /b 0
