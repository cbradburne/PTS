// usb_tx_guard.h — the hub's USB port starts sending again by itself.
//
// Each time the PC collects a packet from the S3's USB serial port, the port
// raises an interrupt, and the board library sends the next packet from there
// (arduino-esp32 3.3.11, HWCDC.cpp).  Lose that one interrupt and the hub never
// speaks again: the library waits for the PC to collect a packet that is not
// there, and later writes only queue up behind it.
//
// Seen 2026-12-24: the bench hub went silent on USB after 38.6 h.  Its radio,
// its WiFi and what it heard from the PC all still worked, and it was still
// silent 6 h later, and through a restart of the PC app.  Read out through the
// chip's debug port, it had 8186 of 8192 bytes waiting, the interrupt enabled,
// no packet on its way and no "collected" flag left to raise it.  Telling the
// port once to send what it had cleared all of it within 0.1 s.
//
// The library clears that flag itself when the interrupt finds a packet still
// on its way.  Usually the PC collects the packet a moment later and raises the
// flag again; if it does so in that same instant, the new flag is cleared too.
//
// So the hub looks for the one thing a working port never shows: data waiting
// and nothing on its way.  Seen on two looks in a row, it is stuck, and the hub
// tells it to send.  A port nobody reads is not stuck: a packet is on its way
// there, for as long as it takes, and the hub leaves it alone.
//
// Pure C++, no Arduino: tools/test_usb_tx_guard.py compiles it here.  Used from
// one task (loop()), so it takes no lock.
#pragma once
#include <stdint.h>
#include "clock_age.h"

#define USB_TX_LOOK_MS 5        // between looks: stuck is over within about 10 ms

struct UsbTxGuard {
    uint32_t look_ms = 0;       // the last look
    bool     seen    = false;   // it looked stuck then
    bool     told    = false;   // told to send, and not yet seen to have done so
    uint32_t held    = 0;       // what was waiting when it was told
    uint16_t freed   = 0;       // times it was stuck and sent again, since start-up

    // Time for another look?
    bool due(uint32_t now) {
        if (clock_age_ms(now, look_ms) < USB_TX_LOOK_MS) return false;
        look_ms = now;
        return true;
    }

    // One look: the bytes the library holds, and whether the port has nothing
    // on its way to the PC.  True: tell the port to send, now.
    bool look(uint32_t waiting, bool port_empty) {
        if (told && waiting < held) {           // it did send
            told = false;
            freed++;
        }
        const bool stuck = waiting > 0 && port_empty;
        const bool twice = stuck && seen;
        seen = stuck;
        if (!twice) return false;
        told = true;
        held = waiting;
        return true;
    }
};
