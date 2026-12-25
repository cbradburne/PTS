#pragma once
/*
 * sha256.h — SHA-256, and the two things made from it that a wireless update needs.
 *
 *   Sha256       the fingerprint of the new firmware: every byte arrived as it was
 *   hmac_sha256  the same with a key: whoever sent it knows the rig's password
 *   pbkdf2       that key from the password, slow on purpose, so that a password
 *                cannot be guessed from what is overheard at any useful speed
 *
 * One copy for every board, the Teensy included, checked against Python's own in
 * tools/test_fw_update.py.  FIPS 180-4, RFC 2104, RFC 8018.
 */
#include <stdint.h>
#include <string.h>

struct Sha256 {
    uint32_t h[8];
    uint64_t total;
    uint8_t  block[64];
    uint8_t  held;                    // bytes waiting in block

    Sha256() { reset(); }

    void reset() {
        static const uint32_t H0[8] = {
            0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
            0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
        memcpy(h, H0, sizeof(h));
        total = 0;
        held  = 0;
    }

    void add(const uint8_t *p, uint32_t n) {
        total += n;
        while (n) {
            uint32_t take = 64u - held;
            if (take > n) take = n;
            memcpy(block + held, p, take);
            held = (uint8_t)(held + take);
            p += take; n -= take;
            if (held == 64) { _mix(block); held = 0; }
        }
    }

    void done(uint8_t out[32]) {
        const uint64_t bits = total * 8;
        const uint8_t  one = 0x80, zero = 0;
        add(&one, 1);
        while (held != 56) add(&zero, 1);
        uint8_t len[8];
        for (int i = 0; i < 8; i++) len[i] = (uint8_t)(bits >> (56 - 8 * i));
        add(len, 8);
        for (int i = 0; i < 32; i++) out[i] = (uint8_t)(h[i / 4] >> (24 - 8 * (i % 4)));
    }

    static uint32_t _ror(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

    void _mix(const uint8_t *p) {
        static const uint32_t K[64] = {
            0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
            0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
            0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
            0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
            0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
            0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
            0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
            0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2 };
        uint32_t w[64];
        for (int i = 0; i < 16; i++)
            w[i] = ((uint32_t)p[4*i] << 24) | ((uint32_t)p[4*i+1] << 16) |
                   ((uint32_t)p[4*i+2] << 8) | p[4*i+3];
        for (int i = 16; i < 64; i++) {
            uint32_t a = w[i-15], b = w[i-2];
            w[i] = w[i-16] + (_ror(a,7) ^ _ror(a,18) ^ (a >> 3)) +
                   w[i-7]  + (_ror(b,17) ^ _ror(b,19) ^ (b >> 10));
        }
        uint32_t a=h[0], b=h[1], c=h[2], d=h[3], e=h[4], f=h[5], g=h[6], k=h[7];
        for (int i = 0; i < 64; i++) {
            uint32_t t1 = k + (_ror(e,6) ^ _ror(e,11) ^ _ror(e,25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
            uint32_t t2 = (_ror(a,2) ^ _ror(a,13) ^ _ror(a,22)) + ((a & b) ^ (a & c) ^ (b & c));
            k = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=k;
    }
};

// A keyed fingerprint.  Key: up to 64 bytes.
struct HmacSha256 {
    Sha256  in;
    uint8_t outer[64];

    HmacSha256(const uint8_t *key, uint32_t klen) {
        uint8_t inner[64] = {};
        memcpy(inner, key, klen > 64 ? 64 : klen);
        for (int i = 0; i < 64; i++) { outer[i] = inner[i] ^ 0x5c; inner[i] ^= 0x36; }
        in.add(inner, 64);
    }
    void add(const uint8_t *p, uint32_t n) { in.add(p, n); }
    void done(uint8_t out[32]) {
        in.done(out);
        Sha256 o;
        o.add(outer, 64);
        o.add(out, 32);
        o.done(out);
    }
};

// 32 bytes of key from a password.  `rounds` of it: 4096 take an ESP32 a fifth of
// a second, once.
static inline void pbkdf2_sha256(const char *password, const char *salt,
                                 uint32_t rounds, uint8_t out[32]) {
    const HmacSha256 start((const uint8_t *)password, (uint32_t)strlen(password));
    uint8_t u[32];
    HmacSha256 first = start;
    const uint8_t block1[4] = {0, 0, 0, 1};
    first.add((const uint8_t *)salt, (uint32_t)strlen(salt));
    first.add(block1, 4);
    first.done(u);
    memcpy(out, u, 32);
    for (uint32_t r = 1; r < rounds; r++) {
        HmacSha256 m = start;
        m.add(u, 32);
        m.done(u);
        for (int i = 0; i < 32; i++) out[i] ^= u[i];
    }
}
