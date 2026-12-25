/*
 * A Teensy firmware for place 1 or 2 of the flash (fw_places.h), instead of its start.
 *
 * Handed to the linker after the Teensy core's own script, by tools/build.sh and
 * tools\build.bat, with FW_PLACE set to the place.  All it does is to move the flash
 * region; everything else is as in the core's script, whichever version is installed.
 * The linker remarks on that: "redeclaration of memory region `FLASH'".
 */
MEMORY
{
	FLASH (rwx): ORIGIN = 0x60000000 + FW_PLACE * 0x100000, LENGTH = 1024K
}
