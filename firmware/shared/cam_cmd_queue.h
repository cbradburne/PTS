// cam_cmd_queue.h — a camera's commands wait here for the one Bluetooth write
// that may be out at a time, and while one waits, a newer value for the same
// setting takes its place.
//
// The mount used to hand every CMD_CAM_CONTROL straight to NimBLE.  NimBLE will
// take up to CONFIG_BT_NIMBLE_GATT_MAX_PROCS (4) writes at once and does not
// wait for the camera to answer one before sending the next, which ATT does not
// allow; past four it refuses them.  A held − or + in the PC app's camera panel
// repeats every 120 ms, and the camera answers a write in one or two connection
// events of 100-200 ms.  On 2026-11-27 two such bursts of six (cam3 12:08:06,
// cam2 12:10:08) each ended in CAMERA WRITE FAILED.
//
// Now one write is out at a time and the rest wait here.  A command that sets
// the same thing as one still waiting replaces it in its place in the line, so a
// held button sends the camera the value it has reached, not every value it
// passed on the way.  Everything else keeps its order.
//
// Pure C++, no Arduino: tools/test_cam_cmd_queue.py compiles it here.  Only the
// mount's loop task touches it (esp_mount_amoled175/ble_camera.h).
#pragma once
#include <stdint.h>
#include <string.h>

// A Blackmagic command: [0] destination camera, [1] length, [2] command id,
// [3] reserved, [4] category, [5] parameter, [6] data type, [7] operation
// (0 = assign, 1 = offset or toggle), then the value.
//
// Two commands set the same thing when everything but the value matches and
// both ASSIGN.  An offset never merges: two "+1"s are +2, and only an assign
// makes the older one pointless.  A trigger with no value, such as autofocus,
// merges with itself, and pressing it twice while the first press waits still
// focuses once, which is what the second press was asking for.
static inline bool cam_cmd_same_setting(const uint8_t *a, unsigned na,
                                        const uint8_t *b, unsigned nb) {
    return na == nb && na >= 8
        && a[0] == b[0] && a[2] == b[2] && a[4] == b[4] && a[5] == b[5]
        && a[6] == b[6] && a[7] == 0 && b[7] == 0;
}

template <unsigned DEPTH, unsigned MAXLEN>
struct CamCmdQueue {
    uint8_t  data[DEPTH][MAXLEN];
    uint8_t  len[DEPTH] = {};
    unsigned head = 0, count = 0;

    enum Verdict { QUEUED, REPLACED, FULL, BAD_LENGTH };

    Verdict offer(const uint8_t *d, unsigned n) {
        if (n == 0 || n > MAXLEN || n > 255) return BAD_LENGTH;
        for (unsigned i = 0; i < count; i++) {
            unsigned k = (head + i) % DEPTH;
            if (cam_cmd_same_setting(data[k], len[k], d, n)) {
                memcpy(data[k], d, n);
                return REPLACED;
            }
        }
        if (count >= DEPTH) return FULL;
        unsigned tail = (head + count) % DEPTH;
        memcpy(data[tail], d, n);
        len[tail] = (uint8_t)n;
        count++;
        return QUEUED;
    }

    // The command whose turn it is.  Once it is taken it is no longer waiting,
    // so nothing can replace it: what is on its way to the camera stays as sent.
    bool next(uint8_t *d, uint16_t *n) {
        if (count == 0) return false;
        memcpy(d, data[head], len[head]);
        *n = len[head];
        head = (head + 1) % DEPTH;
        count--;
        return true;
    }

    // Throws away everything waiting, and says how many that was.
    unsigned clear() {
        unsigned c = count;
        head = count = 0;
        return c;
    }
};
