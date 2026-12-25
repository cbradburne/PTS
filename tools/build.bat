@echo off
REM build.bat - compile and flash firmware with arduino-cli on Windows.
REM
REM   tools\build.bat hubeth              compile one target
REM   tools\build.bat flash hubeth COM13  compile + upload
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
REM NOT SUPPORTED HERE: naming a satellite (SAT_NAME).  Passing a quoted string
REM through cmd, arduino-cli and gcc needs escaping that differs from sh, and
REM shipping an untested version of it would silently bake the quote characters
REM into the SSID.  Use tools\build.sh on macOS, or uncomment the SAT_NAME define
REM in esp32_satellite.ino.
REM
REM The WiFi AP password is NOT set that way and does not need to be.  Put it in
REM firmware\shared\ap_secret.h (copy the .example beside it); every target that
REM raises an access point picks it up, on both build scripts, with no quoting to
REM get wrong.  ONE CATCH, and it is silent: arduino-cli reads the sketch's
REM dependencies from the LAST build, so a header that did not exist then does
REM not trigger a rebuild - you would flash the published placeholder and only
REM find out when a phone will not join.  After CREATING or EDITING ap_secret.h,
REM clear the target once:
REM
REM     rmdir /s /q "%%OUT%%\<target>"
REM
REM build.sh does this automatically; the cmd equivalent is not shipped here
REM untested, for the same reason SAT_NAME is not.

setlocal enabledelayedexpansion

REM Resolved to a full path, and arduino-cli is given an ABSOLUTE --build-path,
REM exactly as build.sh does.  A relative one is resolved against the working
REM directory - a difference from the sh script that buys nothing and is one
REM more thing to suspect when a link fails.
for %%i in ("%~dp0..") do set "REPO=%%~fi"
pushd "%REPO%" || (echo cannot find repo root & exit /b 1)
set "OUT=%REPO%\.build"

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
    echo        tools\build.bat flash ^<target^> ^<port^>
    echo.
    echo targets: hub hubeth amoled sat teensy teensyts3 p4display
    goto :fail
)

REM teensy-1, teensyts3-2 and so on: a Teensy's firmware runs only from where it was
REM linked for, and wireless updates go to two places of their own in its memory
REM (firmware\shared\fw_places.h).  The PC app builds and sends these.
set "PLACE="
set "BASE=%TARGET%"
for %%t in (teensy teensyts3) do for %%p in (1 2) do if /i "%TARGET%"=="%%t-%%p" (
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

REM Linked for its place.  The core's postbuild.1 hands every build to the Teensy
REM Loader, whose next press of the board's button would flash it: not this one.
set EXTRA=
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
if /i "%TARGET%"=="teensyts3" set "START=1"
if defined START (
    python -c "" >nul 2>&1
    if errorlevel 1 (
        echo    start  not checked: python is not installed
    ) else (
        python "%REPO%\tools\check_teensy_start.py" "%OUT%\%TARGET%"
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
    echo           copy firmware\shared\ap_secret.h.example firmware\shared\ap_secret.h
)

if not defined DO_FLASH goto :done

if "%PORT%"=="" (
    echo.
    echo no port given.  Attached boards:
    arduino-cli board list
    echo.
    echo     tools\build.bat flash %TARGET% COM13
    goto :fail
)

echo -- uploading to %PORT%
arduino-cli upload --fqbn %FQBN% --input-dir "%OUT%\%TARGET%" -p %PORT% "%REPO%\%SKETCH%"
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
if /i "%~1"=="teensy" (
    set "FQBN=teensy:avr:teensy41:usb=serial,speed=600,opt=o2std"
    set "SKETCH=firmware\teensy41_mount"
    set "SKETCHNAME=teensy41_mount.ino"
)
REM The mount on TeensyStep 3 instead of our TeensyStep4, for bench tests:
REM firmware\teensy41_mount_ts3\README.md.
if /i "%~1"=="teensyts3" (
    set "FQBN=teensy:avr:teensy41:usb=serial,speed=600,opt=o2std"
    set "SKETCH=firmware\teensy41_mount_ts3"
    set "SKETCHNAME=teensy41_mount_ts3.ino"
)
REM The P4 hub display (Waveshare ESP32-P4-WIFI6-Touch-LCD-7B).  Built for v3.x
REM chips, as the first board is; for a P4 older than v3.00 first
REM   set CHIP=prev3
REM The flasher does not check: the wrong build flashes, then restarts endlessly.
REM Its log is on the "UART" Type-C at 115200.
if /i "%~1"=="p4display" (
    set "FQBN=esp32:esp32:esp32p4:ChipVariant=postv3,PSRAM=enabled,FlashSize=32M,PartitionScheme=app5M_fat24M_32MB,USBMode=hwcdc,CDCOnBoot=default"
    if /i "%CHIP%"=="prev3" set "FQBN=esp32:esp32:esp32p4:ChipVariant=prev3,PSRAM=enabled,FlashSize=32M,PartitionScheme=app5M_fat24M_32MB,USBMode=hwcdc,CDCOnBoot=default"
    set "SKETCH=firmware\esp32_display_p4"
    set "SKETCHNAME=esp32_display_p4.ino"
    set "BAUD=115200"
)
exit /b 0
