/*
 * protocol_golden.cpp — C side of the cross-language protocol golden test.
 *
 * Compiled and driven by tools/check_protocol.py.  Includes the CANONICAL
 * protocol header (firmware/shared/protocol.h) so the exact code the firmware
 * runs is what gets tested against the Python implementation.
 *
 * Modes:
 *   golden emit            print CRC vectors and built packets:
 *                            CRC <input-hex|-> <crc16 as 4 hex digits>
 *                            PKT <case-name> <packet-hex>
 *   golden parse           read one hex string per line on stdin, feed it
 *                          byte-by-byte through pkt_feed(), print per line:
 *                            PARSE <n> OK <mount> <seq> <cmd-hex> <plen> <payload-hex|->
 *                            PARSE <n> REJ
 *
 * The case parameters here are mirrored in check_protocol.py — a mismatch in
 * either the parameters or the wire encoding fails the check.
 */
#include <cstdio>
#include <cstring>
#include <vector>

#include "../firmware/shared/protocol.h"

static void print_hex(const uint8_t *d, size_t n) {
    if (n == 0) { fputs("-", stdout); return; }
    for (size_t i = 0; i < n; i++) printf("%02x", d[i]);
}

static void emit_crc(const uint8_t *d, uint16_t n) {
    fputs("CRC ", stdout);
    print_hex(d, n);
    printf(" %04x\n", crc16(d, n));
}

static void emit_pkt(const char *name, const uint8_t *pkt, uint16_t n) {
    printf("PKT %s ", name);
    print_hex(pkt, n);
    fputs("\n", stdout);
}

static int do_emit() {
    // ── CRC vectors ────────────────────────────────────────────────────────
    emit_crc(nullptr, 0);                                    // empty → 0xFFFF
    const uint8_t z = 0x00;
    emit_crc(&z, 1);
    const char *check = "123456789";                         // CCITT-FALSE → 0x29B1
    emit_crc((const uint8_t *)check, 9);

    uint8_t buf[PKT_BUF_SIZE + 4];
    uint16_t n;

    // a: empty payload
    n = build_packet(buf, MOUNT_BROADCAST, 0, CMD_GET_STATE, nullptr, 0);
    emit_pkt("empty_get_state", buf, n);

    // b: 1-byte payload via helper
    n = build_calib_prompt(buf, 3, 0xBEEF, CALIB_SOLVED);
    emit_pkt("calib_prompt", buf, n);

    // c: 10-byte STATUS via build_status — exercises every field incl. the
    //    newest state (STATE_LOOK_AT_PRE_AIM) and active_la_subject byte.
    PayloadStatus st;
    st.state              = STATE_LOOK_AT_PRE_AIM;
    st.flags              = 0xA5;
    st.active_pt_preset   = 2;
    st.active_sl_preset   = 3;
    st.slot_occupied_mask = 0x03FF;
    st.slot_at_mask       = 0x0001;
    st.target_slot        = 0xFF;
    st.active_la_subject  = 0x07;
    n = build_status(buf, 5, 0x1234, &st);
    emit_pkt("status_10b", buf, n);

    // d: ACK helper
    n = build_ack(buf, 2, 0x0102, 0x0304);
    emit_pkt("ack", buf, n);

    // e: NACK helper
    n = build_nack(buf, 4, 0x0505, 0x0607, NACK_NO_REF);
    emit_pkt("nack_no_ref", buf, n);

    // f: max-size payload (232-byte SUBJECT_LIST)
    uint8_t subj[SUBJECT_LIST_PAYLOAD_LEN];
    for (int i = 0; i < SUBJECT_LIST_PAYLOAD_LEN; i++) subj[i] = (uint8_t)(i & 0xFF);
    n = build_subject_list(buf, 1, 0xFFFF, subj);
    emit_pkt("subject_list_232b", buf, n);

    // g: floats on the wire (big-endian IEEE 754)
    n = build_look_at_status(buf, 3, 42, 123.456f, -45.5f, 12.25f, 2, 0x60);
    emit_pkt("look_at_status_floats", buf, n);

    // h: uniform health record (all field widths + signed rssi exercised)
    PayloadHealth ph;
    ph.node_type     = HEALTH_NODE_BRIDGE;
    ph.reset_reason  = 3;
    ph.uptime_s      = 15000;
    ph.free_heap     = 114688;
    ph.min_free_heap = 98304;
    ph.loop_max_ms   = 12;
    ph.tx_fail       = 3;
    ph.rssi          = -58;
    ph.flags         = 0x01;
    ph.node_u32      = 2;
    n = build_health(buf, 0xFE, 7, &ph);
    emit_pkt("health_24b", buf, n);

    // i: live position record (floats + signed i32 + mask)
    n = build_position(buf, 4, 99, -12.5f, 3.25f, 456.75f, -2048, 0x05);
    emit_pkt("position_17b", buf, n);

    // j: a bridge's health with the tail — the 24 uniform bytes, then internal
    //    RAM and the NO_MEM runs that healed, exactly as send_health() writes it.
    {
        uint8_t hp[24 + HEALTH_BRIDGE_TAIL_LEN];
        PayloadHealth hb;
        hb.node_type     = HEALTH_NODE_BRIDGE;
        hb.reset_reason  = 1;
        hb.uptime_s      = 36000;
        hb.free_heap     = 8400000;
        hb.min_free_heap = 8390000;
        hb.loop_max_ms   = 10;
        hb.tx_fail       = 3;
        hb.rssi          = -33;
        hb.flags         = 0x02;
        hb.node_u32      = 0x07010010;
        encode_health_payload(hp, &hb);
        HealthBridgeTail t;
        t.iram_free           = 142000;
        t.iram_min            = 118000;
        t.iram_largest        = 0x0000F00D;
        t.nomem_healed        = 2;
        t.nomem_healed_max_ms = 0x04D2;
        t.reserve_held        = 12288;
        t.nomem_cured         = 3;
        t.scan_devices        = 87;
        t.scan_freed_kb       = 0x0102;
        t.hb_sent             = 0x0B0C;
        t.hb_stale            = 41;
        t.hb_stale_busy       = 0xFFFF;
        t.probe_stale         = 0x0D0E;
        t.pace_waited         = 0x0E0F;
        t.pace_deepest        = 5;
        t.cam_sent            = 0x1112;
        t.cam_replaced        = 9;
        t.cam_failed          = 0xFFFF;
        t.cam_fail_code       = CAM_FAIL_ATT_BASE + 0x0E;
        t.cam_slowest_ms      = 0x0313;
        encode_health_bridge_tail(hp + 24, &t);
        n = build_packet(buf, 2, 0x0203, CMD_HEALTH, hp, sizeof(hp));
        emit_pkt("health_bridge_tail", buf, n);
    }

    // k: the NO_MEM reboot event — the common 14 bytes as the mount builds them,
    //    then the snapshot through the real encoder.  Every width and both
    //    byte orders of each field are exercised, and 0xFFFF for a saturated
    //    interval.
    {
        uint8_t ep[MOUNT_EVENT_NOMEM_PAYLOAD_LEN] = {
            MOUNT_EVENT_NOMEM_REBOOT, 0x00, 0x03, 0x00, 0x01, 0x00, 0x02,
            0x00, 0x03, 0x00, 0xC2, 0x30, 0x67, 0x00 };
        MountNomemSnapshot s;
        s.uptime_s       = 0x01020304;
        s.accepted       = 0x0A0B0C0D;
        s.since_cb_ms    = 0xFFFF;
        s.since_ok_ms    = 110;
        s.since_rx_ms    = 2100;
        s.in_flight      = 1;
        s.leak_floor     = 0;
        s.iram_free      = 41234;
        s.iram_min       = 38000;
        s.iram_largest   = 30100;
        s.chan_now       = 1;
        s.chan_hub       = 6;
        s.loop_max_ms    = 10;
        s.loop_section   = 1;
        s.ble            = MOUNT_NOMEM_BLE_LINKED | MOUNT_NOMEM_BLE_BONDED;
        s.first_cmd      = CMD_STATUS;
        s.cb_during      = 0;
        s.rx_during      = 4;
        s.refused_during = 18;
        encode_mount_nomem_snapshot(ep + MOUNT_EVENT_PAYLOAD_LEN, &s);
        MountNomemLadder l;
        l.steps              = MOUNT_NOMEM_STEP_BLE_PAUSED | MOUNT_NOMEM_STEP_SCAN_FREED
                             | MOUNT_NOMEM_STEP_RESERVE;
        l.ble_stopped        = MOUNT_NOMEM_BLE_SCANNING;
        l.t_pause_ms         = 0;
        l.t_free_ms          = 204;
        l.t_reserve_ms       = 1000;
        l.t_end_ms           = 0x0BBC;
        l.reserve_bytes      = 12288;
        l.iram_after_free    = 0x0001B8A0;
        l.iram_after_reserve = 0x0001E8C0;
        encode_mount_nomem_ladder(ep + MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_NOMEM_SNAP_LEN, &l);
        n = build_packet(buf, 1, 0x0A0B, CMD_MOUNT_EVENT, ep, sizeof(ep));
        emit_pkt("mount_event_nomem", buf, n);
    }

    // l: the link-run event — the common 14 bytes, then the run through the
    //    real encoder.  Negative dBm in all four int8s (one at -128), a
    //    saturated u16, a "never" and a capped time, a run longer than a u16
    //    of ms holds, and distinct bytes in every multi-byte field.
    {
        uint8_t ep[MOUNT_EVENT_LINK_PAYLOAD_LEN] = {
            MOUNT_EVENT_LINK_RUN, 0x00, 0x2F, 0x00, 0x01, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 };
        MountLinkRun r;
        r.uptime_s      = 0x00010203;
        r.dur_ms        = 0x00012345;
        r.fails         = 45;
        r.refused       = 0x0102;
        r.since_ok_ms   = 100;
        r.since_rx_ms   = 0xFFFF;
        r.rx_during     = 1;
        r.t_first_rx    = 6650;
        r.max_cb_gap_ms = 300;
        r.in_flight     = 2;
        r.t_refresh     = 450;
        r.t_reinit      = 1650;
        r.t_wifi        = MOUNT_LINK_T_NEVER;
        r.t_scan        = 0xFFFE;
        r.n_refresh     = 2;
        r.n_reinit      = 1;
        r.chan_start    = 6;
        r.chan_end      = 11;
        r.chan_hub      = 6;
        r.ble_start     = MOUNT_NOMEM_BLE_LINKED | MOUNT_NOMEM_BLE_BONDED;
        r.ble_end       = MOUNT_NOMEM_BLE_SCANNING | MOUNT_NOMEM_BLE_BONDED;
        r.ble_drops     = 1;
        r.cam_notifies  = 0xABCD;
        r.rssi_before   = -46;
        r.noise_before  = -92;
        r.rssi_first    = -45;
        r.noise_first   = -128;
        r.iram_free     = 0x0000EE48;
        encode_mount_link_run(ep + MOUNT_EVENT_PAYLOAD_LEN, &r);
        n = build_packet(buf, 2, 0x0C0D, CMD_MOUNT_EVENT, ep, sizeof(ep));
        emit_pkt("mount_event_link_run", buf, n);
    }

    // m: the link-run event v2 — the 64-byte event, then the radio tail through
    //    the real encoder: a silence below zero (the signed field), "never" as 0,
    //    a full list of events, and distinct bytes in every multi-byte field.
    {
        uint8_t ep[MOUNT_EVENT_LINK_PAYLOAD_LEN_V2] = { MOUNT_EVENT_LINK_RUN };
        MountLinkRun r = {};
        r.uptime_s = 7;
        r.dur_ms   = 5700;
        r.fails    = 36;
        encode_mount_link_run(ep + MOUNT_EVENT_PAYLOAD_LEN, &r);
        MountLinkRadio t = {};
        t.first_fail_ms   = 0x00061A80;
        t.scan_ms         = 0x00061A10;
        t.scan_why        = MOUNT_SCAN_SILENT;
        t.scan_silence_ms = -3;
        t.off_ms          = 0x00061A20;
        t.off_chan        = 1;
        t.back_ms         = 0;
        t.scans           = 0x0102;
        t.scans_done      = 0x0304;
        t.offs            = 0x0506;
        t.scan_aps        = 9;
        t.n_wev           = MOUNT_LINK_WEV_SLOTS;
        const uint8_t  code[] = { MOUNT_WEV_SCAN_DONE, MOUNT_WEV_STA_START,
                                  MOUNT_WEV_STA_DISCONNECTED, MOUNT_WEV_OTHER,
                                  MOUNT_WEV_SCAN_DONE };
        const uint8_t  raw[]  = { 102, 110, 113, 140, 102 };
        const uint32_t ms[]   = { 0x00061000, 0x00061100, 0x00061200, 0x00061300, 0x00062000 };
        for (int i = 0; i < MOUNT_LINK_WEV_SLOTS; i++) {
            t.wev_code[i] = code[i]; t.wev_raw[i] = raw[i]; t.wev_ms[i] = ms[i];
        }
        encode_mount_link_radio(ep + MOUNT_EVENT_LINK_PAYLOAD_LEN, &t);
        n = build_packet(buf, 5, 0x0E0F, CMD_MOUNT_EVENT, ep, sizeof(ep));
        emit_pkt("mount_event_link_v2", buf, n);
    }

    // n: the stall event v2 — a NO_MEM reboot whose snapshot and ladder are zero
    //    here (case k covers them), then the radio tail through the real
    //    encoder at the offset the mount puts it: after the ladder.
    {
        uint8_t ep[MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2] = { MOUNT_EVENT_NOMEM_REBOOT };
        MountLinkRadio t = {};
        t.first_fail_ms   = 0x00A1B2C3;
        t.scan_ms         = 0x00A1B000;
        t.scan_why        = MOUNT_SCAN_SILENT;
        t.scan_silence_ms = -1;
        t.off_ms          = 0x00A1B100;
        t.off_chan        = 1;
        t.back_ms         = 0x00A1D000;
        t.scans           = 7;
        t.scans_done      = 9;
        t.offs            = 11;
        t.scan_aps        = 26;
        t.n_wev           = 1;
        t.wev_code[0]     = MOUNT_WEV_SCAN_DONE;
        t.wev_raw[0]      = 102;
        t.wev_ms[0]       = 0x00A1D100;
        encode_mount_link_radio(ep + MOUNT_EVENT_NOMEM_PAYLOAD_LEN, &t);
        n = build_packet(buf, 3, 0x1011, CMD_MOUNT_EVENT, ep, sizeof(ep));
        emit_pkt("mount_event_nomem_v2", buf, n);
    }

    // o: LIMITS_FOUND with the find's readings — an inverted zoom (negative
    //    range), a home end that stalled and a far end that used up its travel
    //    cap with no lowest sample, so the 0xFFFF "none" crosses the wire too.
    {
        LimitFindReport r = {};
        r.threshold       = 105;
        r.usteps_per_turn = 6400;
        r.leg[0].outcome   = LIMIT_LEG_STALL;
        r.leg[0].travelled = 0x00012345;
        r.leg[0].sg_lowest = 61;
        r.leg[0].sg_last   = 0x0102;
        r.leg[0].trip      = 42;
        r.leg[1].outcome   = LIMIT_LEG_CAP;
        r.leg[1].travelled = 38400;
        r.leg[1].sg_lowest = LIMIT_SG_NONE;
        r.leg[1].sg_last   = 40;
        r.leg[1].trip      = 42;
        r.result    = LIMIT_FIND_UNSURE;
        r.speed     = 0x0C80;
        r.crossings = 4; r.runs = 19; r.late = 3; r.strays = 2;
        r.latest    = 0x0203;
        r.taken_off = 0x0405;
        r.spread    = 0x0607;
        n = build_limits_found_report(buf, 2, 0x2122, AXIS_ZOOM, -9200, -400, &r);
        emit_pkt("limits_found_report", buf, n);
    }

    // One run at an end stop: places below zero, no lowest reading, and as long a
    // trace as there is room for.
    {
        static LimitRunReport r = {};
        r.axis = AXIS_ZOOM; r.run = 7; r.flags = LIMIT_RUN_FAR | LIMIT_RUN_PULSE;
        r.kind = 3; r.outcome = LIMIT_LEG_STALL; r.crossing = 2;
        r.speed = 0x0C80; r.trip = 24;
        r.from = -1500; r.armed = 0x00012345; r.noticed = 18122; r.stands = 18130; r.past = -640;
        r.pulses = 3; r.longest_us = 0x00010203; r.last_us = 512; r.blips = 9;
        r.sg_lowest = LIMIT_SG_NONE; r.sg_mean = 61; r.sg_lost = 0x0102;
        r.trace_from = -32;
        r.n_trace = LIMIT_RUN_TRACE_MAX;
        for (int i = 0; i < LIMIT_RUN_TRACE_MAX; i++) r.trace[i] = (uint8_t)(i + 76);
        n = build_find_run(buf, 1, 0x2324, &r);
        emit_pkt("find_run", buf, n);
    }

    // p: SOLVED with how far the sightings missed — negative and positive
    //    hundredths, a value that rounds (0.125 -> 13), and the flags.
    n = build_calib_solved_miss(buf, 5, 0x3132, 0.125f, -0.45f, -1.5f, 2.99f,
                                7, SUBJECT_MISS_APPLIED);
    emit_pkt("calib_solved_miss", buf, n);

    // q: which aim is asked for, and where; and SOLVED with all it came from.
    {
        uint8_t p[SUBJECT_SOLVED_PAYLOAD_LEN];
        encode_calib_prompt(p, CALIB_WAIT_SET_B, CALIB_AIM_THIRD, CALIB_AT_AN_END);
        n = build_packet(buf, 5, 0x3334, CMD_CALIB_PROMPT, p, CALIB_PROMPT_PAYLOAD_LEN);
        emit_pkt("calib_step", buf, n);
        const SubjectSolved s = { 6, SUBJECT_MISS_APPLIED | SUBJECT_MISS_THREE_AIMS,
                                  { { 0.01f, -0.02f }, { 0.03f, -0.04f }, { 0.05f, -0.06f } },
                                  -1.70f, 0.40f, { 2.47f, 0.70f }, { 5.25f, 1265.5f, -637.75f },
                                  { { 45.26f, 27.99f }, { -64.22f, 18.98f }, { -23.17f, 36.17f } } };
        encode_subject_solved(p, s);
        n = build_packet(buf, 5, 0x3536, CMD_CALIB_PROMPT, p, SUBJECT_SOLVED_PAYLOAD_LEN);
        emit_pkt("calib_solved", buf, n);
    }

    return 0;
}

static int hexval(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int do_parse() {
    char line[4096];
    int lineno = 0;
    while (fgets(line, sizeof(line), stdin)) {
        lineno++;
        std::vector<uint8_t> bytes;
        for (int i = 0; line[i] && line[i] != '\n' && line[i + 1]; i += 2) {
            int hi = hexval(line[i]), lo = hexval(line[i + 1]);
            if (hi < 0 || lo < 0) break;
            bytes.push_back((uint8_t)((hi << 4) | lo));
        }

        PacketParser parser;
        pkt_parser_init(&parser);
        ParsedPacket pkt;
        bool got = false;
        // Copy out the first completed packet (payload points into parser buf).
        uint8_t  payload_copy[PACKET_MAX_PAYLOAD];
        uint8_t  plen = 0, mount = 0;
        uint16_t seq = 0; uint8_t cmd = 0;
        for (uint8_t b : bytes) {
            if (pkt_feed(&parser, b, &pkt)) {
                got   = true;
                mount = pkt.mount_id;
                seq   = pkt.seq;
                cmd   = (uint8_t)pkt.cmd;
                plen  = pkt.payload_len;
                memcpy(payload_copy, pkt.payload, plen);
                break;
            }
        }
        if (got) {
            printf("PARSE %d OK %u %u %02x %u ", lineno, mount, seq, cmd, plen);
            print_hex(payload_copy, plen);
            fputs("\n", stdout);
        } else {
            printf("PARSE %d REJ\n", lineno);
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "emit") == 0)  return do_emit();
    if (argc >= 2 && strcmp(argv[1], "parse") == 0) return do_parse();
    fprintf(stderr, "usage: %s emit|parse\n", argv[0]);
    return 2;
}
