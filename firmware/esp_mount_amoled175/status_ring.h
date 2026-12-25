#pragma once
/*
 * status_ring.h — the ring round the edge of the mount's own screen.
 *
 * It has the colour of what the mount is doing.  On air it is bright red and on preview
 * bright green, and wider, to be seen from further away than the screen can be read.
 *
 * The mount's loop draws the screen itself and does nothing else meanwhile.  As one LVGL
 * object with a border, the ring had the whole screen for its box, and every new colour
 * held the loop up for about 215 ms.  So it is drawn in pieces, and a new look goes on a
 * few of them at a time, from the top down both sides: the ring takes a fifth of a second,
 * and the loop is never held up for more than a small part of that.
 */
#include <lvgl.h>

#define RING_PIECES   24        // 15 degrees each, clockwise from the top
#define RING_AT_ONCE   4        // two on the right and two on the left, each time LVGL draws

struct RingLook {
    uint32_t color;             // 0xRRGGBB
    uint8_t  width;             // from the outer edge inwards
    bool operator==(const RingLook &o) const { return color == o.color && width == o.width; }
};

class StatusRing {
public:
    // cx, cy: the centre of the screen.  r: from there to the ring's outer edge.
    void build(lv_obj_t *scr, int cx, int cy, int r, RingLook look) {
        _cx = cx; _cy = cy; _r = r;
        _want = look;
        for (RingLook &p : _piece) p = look;
        _obj = lv_obj_create(scr);
        lv_obj_remove_style_all(_obj);
        lv_obj_set_pos(_obj, cx - r, cy - r);
        lv_obj_set_size(_obj, 2 * r, 2 * r);
        lv_obj_remove_flag(_obj, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
        lv_obj_add_event_cb(_obj, [](lv_event_t *e) {
            ((StatusRing *)lv_event_get_user_data(e))->draw(lv_event_get_layer(e));
        }, LV_EVENT_DRAW_MAIN, this);
        lv_timer_create([](lv_timer_t *t) {
            ((StatusRing *)lv_timer_get_user_data(t))->step();
        }, LV_DEF_REFR_PERIOD, this);
    }

    // How it should look from now on.  Costs nothing while that is how it looks.
    void show(RingLook look) { _want = look; }

private:
    lv_obj_t *_obj = nullptr;
    int       _cx = 0, _cy = 0, _r = 0;
    RingLook  _want = {};
    RingLook  _piece[RING_PIECES] = {};

    // Where a piece begins, in LVGL's degrees: 0 is at three o'clock.
    static int angle(int piece) { return (270 + piece * (360 / RING_PIECES)) % 360; }

    // The next few pieces that do not look right yet.
    void step() {
        for (int i = 0, n = 0; i < RING_PIECES && n < RING_AT_ONCE; i++) {
            const int k = i % 2 ? RING_PIECES - 1 - i / 2 : i / 2;
            RingLook &p = _piece[k];
            if (p == _want) continue;
            lv_area_t a;
            lv_draw_arc_get_area(_cx, _cy, _r, angle(k), angle(k) + 360 / RING_PIECES,
                                 LV_MAX(p.width, _want.width), false, &a);
            lv_area_increase(&a, 2, 2);         // its smoothed edges
            p = _want;
            lv_obj_invalidate_area(_obj, &a);
            n++;
        }
    }

    // Neighbours that look the same are drawn as one arc, or a seam would show between them.
    void draw(lv_layer_t *layer) {
        lv_draw_arc_dsc_t d;
        lv_draw_arc_dsc_init(&d);
        d.center.x = _cx;
        d.center.y = _cy;
        d.radius   = _r;
        int from = 0;                           // a piece that differs from the one before it
        while (from < RING_PIECES && _piece[from] == _piece[(from + RING_PIECES - 1) % RING_PIECES]) from++;
        const bool whole = from == RING_PIECES;
        for (int i = 0, n; i < RING_PIECES; i += n) {
            const RingLook &p = _piece[(from + i) % RING_PIECES];
            for (n = 1; i + n < RING_PIECES && _piece[(from + i + n) % RING_PIECES] == p; n++) {}
            d.color       = lv_color_hex(p.color);
            d.width       = p.width;
            d.start_angle = whole ? 0 : angle((from + i) % RING_PIECES);
            d.end_angle   = d.start_angle + n * (360 / RING_PIECES);
            lv_draw_arc(layer, &d);
        }
    }
};
