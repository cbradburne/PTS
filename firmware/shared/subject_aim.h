#pragma once
/*
 * subject_aim.h — where a look-at subject is, from the aims taught at it along the
 * rail, and how the camera is kept on it.
 *
 * Two aims give two sightlines, and the subject is where they come closest.  That
 * is right only if the reference is: every angle counts from Set Ref, and one that
 * was 1.7 degrees off square to the rail (the bench mount, 2026-12-22) puts the
 * subject in the wrong place.  The camera is still on it at both ends, where the
 * miss is put back, and misses it in between: by a degree or two at 40 cm, by more
 * the nearer the subject is.  Two aims cannot tell.  Four angles for a point's
 * three coordinates leave next to nothing over to notice it by.
 *
 * A third aim gives two more, and with them the reference's own error can be worked
 * out as well: how far off square to the rail, and how far off level, all the angles
 * of this subject are.  In a simulation of thousands of mounts, each a little wrong
 * in every way at once, the worst miss anywhere between the ends came down from
 * 1.9 to 0.3 degrees for a subject 40 cm from the rail, and from 0.8 to 0.3 at
 * 70 cm.  From about twice the rail's length on, two aims are as good as three.
 *
 * The subject can be on either side of the rail: in front of it, where the camera
 * looks at Ref 0/0, or behind it, with the camera turned round (subject_pan()).
 *
 * Whatever is worked out here is this subject's alone.  The reference and every
 * other subject stay as they are: see teach_from_two() in the mount's sketch.
 *
 * Plain arithmetic, no Arduino: tools/test_subject_aim.py runs it on a computer.
 */
#include <math.h>
#include <stdint.h>

// How far each aim that was taught missed the point worked out from them, so that
// it can be put back.
//
// Sightlines aimed by hand almost never cross, so the point lies on none of them,
// and aiming at it from where Set was pressed moved the camera off the shot the
// operator had just set: "the look-at move shouldn't suddenly move the pan-tilt when
// the pan-tilt is actually at the set position I just stored... they are absolute
// values that I created" (2026-11-18).
//
// The aim at a place on the rail is the point's, plus this miss faded from one
// taught place to the next and held beyond the first and the last.  Where it was
// taught, the camera therefore points exactly as it was set.
//
// And which way round the head was, so that it goes back the same way.
struct SubjectAimFix {
    struct At { float mm = 0.0f, pan = 0.0f, tilt = 0.0f; };     // observed minus worked out, degrees
    At       at[3];              // in the order they lie along the rail
    uint32_t n = 0;              // how many of them are taught: 0 (nothing to put back), 2 or 3
    int32_t  half_turns = 0;     // the head's, for this subject: see subject_pan()

    void add(float mm, float pan, float tilt) {
        if (n >= 3) return;
        uint32_t i = n++;
        for (; i > 0 && at[i - 1].mm > mm; i--) at[i] = at[i - 1];
        at[i].mm = mm;  at[i].pan = pan;  at[i].tilt = tilt;
    }
};

// What to put back at one place on the rail.  Two aims taught at the same place
// leave nothing to fade across, so they share their average.
static inline void subject_fix_at(const SubjectAimFix &f, float mm, float *pan, float *tilt) {
    *pan = *tilt = 0.0f;
    if (f.n == 0) return;
    const uint32_t i = (f.n == 3 && mm > f.at[1].mm) ? 1 : 0;
    const SubjectAimFix::At &a = f.at[i], &b = f.at[i + 1];
    const float span = b.mm - a.mm;
    const float u = span < 1.0f ? 0.5f : fmaxf(0.0f, fminf(1.0f, (mm - a.mm) / span));
    *pan  = a.pan  + (b.pan  - a.pan)  * u;
    *tilt = a.tilt + (b.tilt - a.tilt) * u;
}

// The pan at a point, degrees: dx along the rail from the camera and dz into the room,
// which is negative behind the rail.
//
// The arc tangent alone tells which way the point lies, from -180 to 180 degrees.  Behind
// the rail that is not enough.  As the slider passes the subject it goes over from the one
// to the other, and the head would have to turn right round in that moment.  And the head
// can be turned to such a subject either way: it has to go back the way the operator
// turned it, or its cables wind up.  (Stored positions always have.)
//
// So a subject has its half turns: 0 in front of the rail, 1 or -1 behind it, and two more
// for a head that had been right round before.  The pan is always within 90 degrees of
// them, and nothing in it ever jumps.
static inline float subject_pan(float dx, float dz, int32_t half_turns) {
    const float side = (half_turns & 1) ? -1.0f : 1.0f;
    return atan2f(side * dx, side * dz) * (180.0f / (float)M_PI) + 180.0f * (float)half_turns;
}

// The half turns nearest to where the head is, for a subject at this z...
static inline int32_t subject_half_turns(float pan, float z) {
    return z < 0.0f ? 2 * (int32_t)lroundf((pan - 180.0f) / 360.0f) + 1
                    : 2 * (int32_t)lroundf(pan / 360.0f);
}
// ...and for a point wherever the head is looking.
static inline int32_t subject_half_turns(float pan) {
    return (int32_t)lroundf(pan / 180.0f);
}

// One aim: where the camera stood, and what it read against the reference.
struct SubjectSight {
    float wx, wy;                // along the rail's horizontal and up, mm
    float pan, tilt;             // degrees
};

struct SubjectFit {
    float x, y, z;               // the subject, mm; z into the room
    float square, level;         // what the reference adds to every pan, and to every tilt, degrees
    float left_pan[3], left_tilt[3];     // what each aim still misses that by
    float worst;                 // the biggest of those, as an angle across the picture
    float cost;                  // how unlikely all of it is: see below
};

// How big an error to expect, degrees.  Of an aim: a hand on a stick and a cross on
// a screen.  Of the reference: a camera squared up to a rail by eye, and levelled.
// They only have to be about right.  Anything from 3 to 10 degrees off square, and
// from 1 to 5 off level, comes to the same.
static constexpr double SUBJECT_AIM_ERR    = 0.3;
static constexpr double SUBJECT_SQUARE_ERR = 5.0;
static constexpr double SUBJECT_LEVEL_ERR  = 2.0;

// Three aims that do not go together were not on the same thing, or the reference
// was moved between them.  As unlikely as one of them being 3 degrees out, which is
// the most that is put back with two (SUBJECT_AIM_FIX_MAX_DEG): fewer than one honest
// set in a thousand is as bad, and of those where the third was 12 degrees off, 98 in
// 100 are worse at 1.5 m, and 2 in 3 at 20 cm, where the reference can explain more.
//
// Far off, 3 degrees is the next seat but one, so from 3 m on it takes less, down to
// 1.5 degrees.  Half a metre beside the subject at 12 m, 95 in 100 are left out;
// with the same limit all the way, none.  And leaving a good one out costs nothing
// there: two aims are enough.
static constexpr float SUBJECT_COST_MAX    = 100.0f;
static constexpr float SUBJECT_COST_FAR_MM = 3000.0f;
static constexpr float SUBJECT_COST_MIN    = 25.0f;

// No subject is nearer to the rail than this.
static constexpr double SUBJECT_Z_MIN_MM   = 10.0;

// Pan and tilt from (wx, wy) to a point, degrees.
static inline void subject_look(double wx, double wy, const double p[3],
                                double *pan, double *tilt) {
    const double dx = p[0] - wx, dy = p[1] - wy, h = sqrt(dx * dx + p[2] * p[2]);
    *pan  = atan2(dx, p[2]) * (180.0 / M_PI);
    *tilt = atan2(dy, h)    * (180.0 / M_PI);
}

// The biggest group of these equations, solved in place: a is n x n and symmetric,
// b the right-hand side and then the answer.
static inline bool subject_solve_5(double a[5][5], double b[5]) {
    for (int i = 0; i < 5; i++) {
        int top = i;
        for (int r = i + 1; r < 5; r++) if (fabs(a[r][i]) > fabs(a[top][i])) top = r;
        if (!(fabs(a[top][i]) > 1e-12)) return false;
        if (top != i) {
            for (int c = 0; c < 5; c++) { double t = a[i][c]; a[i][c] = a[top][c]; a[top][c] = t; }
            double t = b[i]; b[i] = b[top]; b[top] = t;
        }
        for (int r = i + 1; r < 5; r++) {
            const double f = a[r][i] / a[i][i];
            for (int c = i; c < 5; c++) a[r][c] -= f * a[i][c];
            b[r] -= f * b[i];
        }
    }
    for (int i = 4; i >= 0; i--) {
        for (int c = i + 1; c < 5; c++) b[i] -= a[i][c] * b[c];
        b[i] /= a[i][i];
    }
    return true;
}

// The eight things that should all be small, each over the size to expect of it:
// what three aims miss the point by, and the reference's two errors.  v: the point
// in tenths of a metre, then the two errors in degrees.  J: how each changes with v.
static inline double subject_errors(const SubjectSight s[3], const double v[5],
                                    double r[8], double J[8][5]) {
    const double p[3] = { v[0] * 100.0, v[1] * 100.0, v[2] * 100.0 };
    const double per  = 100.0 * (180.0 / M_PI);          // degrees for a tenth of a metre
    double cost = 0.0;
    for (int j = 0; j < 3; j++) {
        double pan, tilt;
        subject_look(s[j].wx, s[j].wy, p, &pan, &tilt);
        // Across the picture a degree of pan is less the steeper the camera looks.
        const double wt = 1.0 / SUBJECT_AIM_ERR;
        const double wp = wt * fmax(0.05, cos(s[j].tilt * (M_PI / 180.0)));
        r[2 * j]     = wp * remainder(pan  + v[3] - s[j].pan,  360.0);
        r[2 * j + 1] = wt * (tilt + v[4] - s[j].tilt);
        if (!J) continue;
        const double dx = p[0] - s[j].wx, dy = p[1] - s[j].wy;
        const double hh = dx * dx + p[2] * p[2], h = sqrt(hh), dd = hh + dy * dy;
        double *a = J[2 * j], *b = J[2 * j + 1];
        a[0] =  wp * per * p[2] / hh;       b[0] = -wt * per * dy * dx / (h * dd);
        a[1] =  0.0;                        b[1] =  wt * per * h / dd;
        a[2] = -wp * per * dx / hh;         b[2] = -wt * per * dy * p[2] / (h * dd);
        a[3] =  wp;                         b[3] =  0.0;
        a[4] =  0.0;                        b[4] =  wt;
    }
    r[6] = v[3] / SUBJECT_SQUARE_ERR;
    r[7] = v[4] / SUBJECT_LEVEL_ERR;
    if (J) for (int c = 0; c < 5; c++) {
        J[6][c] = c == 3 ? 1.0 / SUBJECT_SQUARE_ERR : 0.0;
        J[7][c] = c == 4 ? 1.0 / SUBJECT_LEVEL_ERR  : 0.0;
    }
    for (int i = 0; i < 8; i++) cost += r[i] * r[i];
    return cost;
}

// From a first guess to where all of that together is smallest: Gauss-Newton steps,
// held back for as long as they do not make it smaller (Levenberg-Marquardt).
static inline double subject_settle(const SubjectSight s[3], double v[5]) {
    double r[8], J[8][5], damp = 1e-3;
    double cost = subject_errors(s, v, r, J);
    for (int round = 0; round < 40; round++) {
        double H[5][5], g[5];
        for (int a = 0; a < 5; a++) {
            g[a] = 0.0;
            for (int i = 0; i < 8; i++) g[a] += J[i][a] * r[i];
            for (int b = 0; b < 5; b++) {
                H[a][b] = 0.0;
                for (int i = 0; i < 8; i++) H[a][b] += J[i][a] * J[i][b];
            }
        }
        for (int a = 0; a < 5; a++) H[a][a] += damp * H[a][a] + 1e-12;
        if (!subject_solve_5(H, g)) break;
        double w[5], rr[8];
        for (int a = 0; a < 5; a++) w[a] = v[a] - g[a];
        w[2] = fmax(w[2], SUBJECT_Z_MIN_MM / 100.0);
        const double c = subject_errors(s, w, rr, nullptr);
        if (c < cost) {
            const bool done = cost - c < 1e-9 * (1.0 + cost);
            for (int a = 0; a < 5; a++) v[a] = w[a];
            cost = subject_errors(s, v, r, J);
            damp = fmax(damp / 5.0, 1e-9);
            if (done) break;
        } else {
            damp *= 8.0;
            if (damp > 1e8) break;
        }
    }
    return cost;
}

// Is it to be believed?  (Right at the rail there is nothing to follow it by.)
static inline bool subject_fits(const SubjectFit &f) {
    const float away = fabsf(f.z);
    if (!(away > SUBJECT_Z_MIN_MM * 1.01)) return false;
    return f.cost <= fmaxf(SUBJECT_COST_MIN, SUBJECT_COST_MAX * fminf(1.0f, SUBJECT_COST_FAR_MM / away));
}

// Three aims, and where two of them put the subject: where it is, and how far the
// reference is out.  For a subject in front of the rail; fit_subject() is for either side.
static inline SubjectFit fit_subject_in_front(const SubjectSight s[3], float x, float y, float z) {
    // From there, and from right in front of each aim: the answer that fits best.
    double best[5] = {}, cost = -1.0;
    const double span = fmax(fabs(s[0].wx - s[1].wx), 100.0);
    for (int k = 0; k < 4; k++) {
        double v[5] = { x / 100.0, y / 100.0, fmax(z, SUBJECT_Z_MIN_MM) / 100.0, 0.0, 0.0 };
        if (k > 0) {
            const SubjectSight &a = s[k - 1];
            const double h = 0.4 * span;
            v[0] = (a.wx + h * sin(a.pan * (M_PI / 180.0))) / 100.0;
            v[1] = (a.wy + h * tan(fmax(-80.0, fmin(80.0, a.tilt)) * (M_PI / 180.0))) / 100.0;
            v[2] = fmax(h * cos(a.pan * (M_PI / 180.0)), SUBJECT_Z_MIN_MM) / 100.0;
        }
        const double c = subject_settle(s, v);
        if (cost < 0.0 || c < cost) { cost = c; for (int a = 0; a < 5; a++) best[a] = v[a]; }
    }

    SubjectFit f;
    f.x = (float)(best[0] * 100.0);  f.y = (float)(best[1] * 100.0);  f.z = (float)(best[2] * 100.0);
    f.square = (float)best[3];       f.level = (float)best[4];
    f.cost   = (float)cost;
    f.worst  = 0.0f;
    for (int j = 0; j < 3; j++) {
        const double p[3] = { best[0] * 100.0, best[1] * 100.0, best[2] * 100.0 };
        double pan, tilt;
        subject_look(s[j].wx, s[j].wy, p, &pan, &tilt);
        const double lp = remainder(s[j].pan - pan - best[3], 360.0), lt = s[j].tilt - tilt - best[4];
        f.left_pan[j]  = (float)lp;
        f.left_tilt[j] = (float)lt;
        f.worst = fmaxf(f.worst, (float)hypot(lp * cos(s[j].tilt * (M_PI / 180.0)), lt));
    }
    return f;
}

// The same wherever the subject is: on the side of the rail where the aims fit better.
// That leaves no doubt, where the first two can: 10 cm from the rail, with a reference
// that is 20 degrees off, they may put it on the wrong side.
//
// Behind the rail, the room is turned half round for the sums: along the rail everything
// changes ends, the camera looks to the front, and what the reference adds to its angles
// stays as it is.
static inline SubjectFit fit_subject(const SubjectSight s[3], float x, float y, float z) {
    SubjectSight t[3];
    for (int j = 0; j < 3; j++) {
        t[j] = s[j];
        t[j].wx  = -s[j].wx;
        t[j].pan = s[j].pan - 180.0f;
    }
    const SubjectFit front = fit_subject_in_front(s, x, y, z);
    SubjectFit behind = fit_subject_in_front(t, -x, y, -z);
    if (!(behind.cost < front.cost)) return front;
    behind.x = -behind.x;
    behind.z = -behind.z;
    return behind;
}
