/*
 * sg_reader.h — asks a TMC2209 for its SG_RESULT without waiting for the answer.
 *
 * TMCStepper's own read holds the loop for about 5 ms, most of it in two fixed
 * delays, so a run at an end stop got one reading in 50 ms: one in six of those
 * the driver works out.  The exchange itself is 12 bytes, 1 ms on the wire.
 * Here the question goes out, the loop goes on, and the answer is picked up when
 * it is there.
 *
 * The driver has one wire for both directions, so the question comes back as an
 * echo, ahead of the answer.  The answer is what starts 05 FF 41 and has the
 * right checksum; the echo has the driver's address in the second place, 00.
 *
 * TMCStepper uses the same port.  Before any call to it, done(): with an answer
 * still on its way the library could take that for its own.
 *
 * No Arduino here, so tools/test_limit_find_readings.py compiles and runs it.
 */
#pragma once
#include <stdint.h>

#define SG_READER_REG      0x41     // SG_RESULT
#define SG_READER_WAIT_US  4000     // the answer takes 1.2 ms; later than this it is lost

static inline uint8_t sg_reader_crc(const uint8_t *d, int n) {
    uint8_t crc = 0;
    for (int i = 0; i < n; i++) {
        uint8_t b = d[i];
        for (int j = 0; j < 8; j++) {
            crc = ((crc >> 7) ^ (b & 1)) ? (uint8_t)((crc << 1) ^ 0x07) : (uint8_t)(crc << 1);
            b >>= 1;
        }
    }
    return crc;
}

template <class Port>
struct SgReader {
    Port    *port     = nullptr;
    bool     waiting  = false;
    uint32_t asked_us = 0;
    uint8_t  rx[8]    = {};         // the last eight bytes received
    uint16_t answers  = 0;
    uint16_t lost     = 0;

    void begin(Port *p) { port = p; waiting = false; answers = lost = 0; }

    void ask(uint32_t now_us) {
        while (port->available()) port->read();
        uint8_t d[4] = { 0x05, 0x00, SG_READER_REG, 0 };
        d[3] = sg_reader_crc(d, 3);
        port->write(d, sizeof d);
        for (uint8_t &b : rx) b = 0;
        waiting  = true;
        asked_us = now_us;
    }

    // True once for each answer.
    bool got(uint32_t now_us, uint16_t *sg) {
        while (waiting && port->available()) {
            for (int i = 0; i < 7; i++) rx[i] = rx[i + 1];
            rx[7] = (uint8_t)port->read();
            if (rx[0] == 0x05 && rx[1] == 0xFF && rx[2] == SG_READER_REG && rx[7] == sg_reader_crc(rx, 7)) {
                *sg = (uint16_t)(((rx[5] << 8) | rx[6]) & 0x3FF);
                waiting = false;
                answers++;
                return true;
            }
        }
        if (waiting && now_us - asked_us > SG_READER_WAIT_US) { waiting = false; lost++; }
        return false;
    }

    // The port is free again: waits for an answer still on its way.
    template <class Clock>
    void done(Clock micros_now) {
        uint16_t ignored;
        while (waiting) got(micros_now(), &ignored);
    }
};
