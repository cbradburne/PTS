/* A small 3D renderer for the manual's build graphic.  Plain WebGL 2, nothing fetched from
   anywhere: the page has to work from GitHub Pages and from a downloaded copy alike.

   Shapes   are built in millimetres out of boxes, rods, plates and tubes  (B3D.Shape)
   Things   place them, and can hold other things                          (B3D.Thing)
   Stage    draws a tree of things: one key light, and a sky of eight faint ones that gives
            the soft shadow under and between parts                        (B3D.Stage)

   The same code makes the videos: draw() then averages many pictures into one, with the
   camera and the lights moved a little each time.  See assets-src/build-animation.       */
"use strict";
window.B3D = (() => {

const RAD = Math.PI / 180;
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const mul = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const len = a => Math.hypot(a[0], a[1], a[2]);
const unit = a => { const l = len(a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const mix = (a, b, k) => Array.isArray(a) ? a.map((v, i) => v + (b[i] - v) * k) : a + (b - a) * k;
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));

/* ── matrices, column by column as GL wants them ─────────────────────────────── */
const M = {
  one: () => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
  mul(a, b) {
    const r = new Array(16);
    for (let c = 0; c < 16; c += 4)
      for (let i = 0; i < 4; i++)
        r[c + i] = a[i] * b[c] + a[i + 4] * b[c + 1] + a[i + 8] * b[c + 2] + a[i + 12] * b[c + 3];
    return r;
  },
  /* Turned about x, then y, then z (degrees), made larger, and moved. */
  pose(p, t = [0, 0, 0], s = 1) {
    const [a, b, c] = t.map(v => v * RAD);
    const ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b), cc = Math.cos(c), sc = Math.sin(c);
    return [cc * cb * s, sc * cb * s, -sb * s, 0,
            (cc * sb * sa - sc * ca) * s, (sc * sb * sa + cc * ca) * s, cb * sa * s, 0,
            (cc * sb * ca + sc * sa) * s, (sc * sb * ca - cc * sa) * s, cb * ca * s, 0,
            p[0], p[1], p[2], 1];
  },
  look(eye, at, up = [0, 0, 1]) {
    const z = unit(sub(eye, at)), x = unit(cross(up, z)), y = cross(z, x);
    return [x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -dot(x, eye), -dot(y, eye), -dot(z, eye), 1];
  },
  lens(fov, aspect, n, f) {
    const t = 1 / Math.tan(fov * RAD / 2);
    return [t / aspect, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0];
  },
  box(r, n, f) { return [1 / r, 0, 0, 0, 0, 1 / r, 0, 0, 0, 0, -2 / (f - n), 0, 0, 0, -(f + n) / (f - n), 1]; },
  point: (m, p) => [0, 1, 2].map(i => m[i] * p[0] + m[i + 4] * p[1] + m[i + 8] * p[2] + m[i + 12]),
  dir: (m, d) => [0, 1, 2].map(i => m[i] * d[0] + m[i + 4] * d[1] + m[i + 8] * d[2]),
};

/* ── shapes ──────────────────────────────────────────────────────────────────── */
const hex = c => [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16));

/* A surface: colour, how rough, metal or not, whether it shines by itself. */
const paint = (c, rough = 0.55, metal = 0, shine = 0) => {
  const [r, g, b] = hex(c);
  return { c: [r, g, b, Math.round(shine * 255)], m: [Math.round(rough * 255), Math.round(metal * 255), 0, 0] };
};

class Shape {
  constructor() { this.f = []; this.b = []; this.i = []; this.m = M.one(); this.was = []; this.on = paint("#cccccc"); }

  /* Everything inside fn is placed at p, turned by t. */
  at(p, t, fn) {
    this.was.push(this.m);
    this.m = M.mul(this.m, M.pose(p, t || [0, 0, 0]));
    fn(this);
    this.m = this.was.pop();
    return this;
  }
  use(surface) { this.on = surface; return this; }

  v(p, n, u = 0, w = 0, picture = 0) {
    this.f.push(...M.point(this.m, p), ...M.dir(this.m, n), u, w);
    this.b.push(...this.on.c, this.on.m[0], this.on.m[1], picture ? 255 : 0, 0);
    return this.f.length / 8 - 1;
  }
  quad(a, b, c, d) { this.i.push(a, b, c, a, c, d); }

  /* From corner to corner, with its edges broken by e. */
  box(a, b, e) {
    const lo = [0, 1, 2].map(k => Math.min(a[k], b[k])), hi = [0, 1, 2].map(k => Math.max(a[k], b[k]));
    const size = sub(hi, lo);
    e = Math.min(e === undefined ? 0.12 : e, Math.min(...size) * 0.45);
    const ids = {};
    for (let ax = 0; ax < 3; ax++) for (const s of [0, 1]) {
      const [p, q] = [(ax + 1) % 3, (ax + 2) % 3], n = [0, 0, 0];
      n[ax] = s ? 1 : -1;
      const face = [[0, 0], [1, 0], [1, 1], [0, 1]].map(([x, y]) => {
        const c = [0, 0, 0];
        c[ax] = s ? hi[ax] : lo[ax];
        c[p] = x ? hi[p] - e : lo[p] + e;
        c[q] = y ? hi[q] - e : lo[q] + e;
        const key = [0, 0, 0]; key[ax] = s; key[p] = x; key[q] = y;
        return ids[ax + ":" + key.join("")] = this.v(c, n);
      });
      if (s) this.quad(...face); else this.quad(...face.reverse());
    }
    if (!(e > 0)) return this;
    for (let ax = 0; ax < 3; ax++) {                 // the broken edges, shaded as if they were round
      const [p, q] = [(ax + 1) % 3, (ax + 2) % 3];
      for (const x of [0, 1]) for (const y of [0, 1]) {
        const id = (face, along) => { const k = [0, 0, 0]; k[ax] = along; k[p] = x; k[q] = y; return ids[face + ":" + k.join("")]; };
        const r = [id(p, 0), id(p, 1), id(q, 1), id(q, 0)];
        if (x === y) r.reverse();
        this.quad(...r);
      }
    }
    for (let k = 0; k < 8; k++) {
      const key = [k & 1, k >> 1 & 1, k >> 2 & 1], s = key.join("");
      const t = [ids["0:" + s], ids["1:" + s], ids["2:" + s]];
      if ((key[0] + key[1] + key[2]) % 2 === 0) t.reverse();
      this.i.push(...t);
    }
    return this;
  }

  /* A round thing standing at p: rings of [radius, height], sharp where a radius repeats. */
  turn(p, rings, seg = 28) {
    for (let k = 0; k + 1 < rings.length; k++) {
      const [r0, z0] = rings[k], [r1, z1] = rings[k + 1];
      const l = Math.hypot(z1 - z0, r1 - r0) || 1, nr = (z1 - z0) / l, nz = (r0 - r1) / l;
      const row = [];
      for (let j = 0; j <= seg; j++) {
        const a = j / seg * 2 * Math.PI, c = Math.cos(a), s = Math.sin(a), n = [c * nr, s * nr, nz];
        row.push(this.v([p[0] + c * r0, p[1] + s * r0, p[2] + z0], n), this.v([p[0] + c * r1, p[1] + s * r1, p[2] + z1], n));
      }
      for (let j = 0; j < seg; j++) this.quad(row[2 * j], row[2 * j + 2], row[2 * j + 3], row[2 * j + 1]);
    }
    return this;
  }
  rod(p, r, h, { seg = 20, e = 0.1, top = r } = {}) {
    e = Math.min(e, h / 3, Math.min(r, top) / 2);
    return this.turn(p, [[0, 0], [r - e, 0], [r, e], [top, h - e], [top - e, h], [0, h]], seg);
  }

  /* A board: an outline (anticlockwise) from z0 to z1.  Its picture has the top in the upper
     half and the underside, as it is seen from below, in the lower one. */
  board(outline, z0, z1, w, h, edge) {
    const cx = outline.reduce((s, p) => s + p[0], 0) / outline.length, cy = outline.reduce((s, p) => s + p[1], 0) / outline.length;
    for (const up of [1, 0]) {
      const uv = p => [up ? 0.5 + p[0] / w : 0.5 - p[0] / w, (0.5 - p[1] / h) / 2 + (up ? 0 : 0.5)];
      const mid = this.v([cx, cy, up ? z1 : z0], [0, 0, up ? 1 : -1], ...uv([cx, cy]), 1);
      const rim = outline.map(p => this.v([p[0], p[1], up ? z1 : z0], [0, 0, up ? 1 : -1], ...uv(p), 1));
      rim.forEach((r, k) => { const n = rim[(k + 1) % rim.length]; this.i.push(...(up ? [mid, r, n] : [mid, n, r])); });
    }
    this.use(edge);
    outline.forEach((p, k) => {
      const q = outline[(k + 1) % outline.length], n = unit([q[1] - p[1], p[0] - q[0], 0]);
      this.quad(this.v([...p, z0], n), this.v([...q, z0], n), this.v([...q, z1], n), this.v([...p, z1], n));
    });
    return this;
  }

  tube(points, r, seg = 10) {
    sweep(points, r, seg, (p, n, u) => this.v(p, n, u), (a, b, c, d) => this.quad(a, b, c, d));
    return this;
  }
}

const roundRect = (w, h, r, x = 0, y = 0, steps = 6) => {
  const out = [];
  for (const [sx, sy, a0] of [[1, -1, -90], [1, 1, 0], [-1, 1, 90], [-1, -1, 180]])
    for (let k = 0; k <= steps; k++) {
      const a = (a0 + k / steps * 90) * RAD;
      out.push([x + sx * (w / 2 - r) + r * Math.cos(a), y + sy * (h / 2 - r) + r * Math.sin(a)]);
    }
  return out;
};
const ring = (r, n = 64) => Array.from({ length: n }, (_, k) => [r * Math.cos(k / n * 2 * Math.PI), r * Math.sin(k / n * 2 * Math.PI)]);

/* A round section carried along points, without twisting.  It closes both ends. */
function sweep(points, r, seg, vert, quad) {
  let side = null;
  const rows = [];
  let along = 0;
  points.forEach((p, k) => {
    const a = points[Math.max(0, k - 1)], b = points[Math.min(points.length - 1, k + 1)], t = unit(sub(b, a));
    if (!side) side = Math.abs(t[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
    side = unit(sub(side, mul(t, dot(side, t))));
    const other = cross(t, side);
    if (k) along += len(sub(p, points[k - 1]));
    const radius = typeof r === "function" ? r(k / (points.length - 1)) : r, row = [];
    for (let j = 0; j <= seg; j++) {
      const c = Math.cos(j / seg * 2 * Math.PI), s = Math.sin(j / seg * 2 * Math.PI);
      const n = [0, 1, 2].map(i => side[i] * c + other[i] * s);
      row.push(vert(add(p, mul(n, radius)), n, along));
    }
    rows.push(row);
  });
  for (let k = 0; k + 1 < rows.length; k++)
    for (let j = 0; j < seg; j++) quad(rows[k][j], rows[k][j + 1], rows[k + 1][j + 1], rows[k + 1][j]);
}

/* The way a lead hangs between two ends: it leaves each along its own direction. */
function curve(a, da, b, db, n = 40) {
  const p1 = add(a, da), p2 = add(b, db), out = [];
  for (let k = 0; k <= n; k++) {
    const t = k / n, s = 1 - t;
    out.push([0, 1, 2].map(i => s * s * s * a[i] + 3 * s * s * t * p1[i] + 3 * s * t * t * p2[i] + t * t * t * b[i]));
  }
  return out;
}

/* ── things ──────────────────────────────────────────────────────────────────── */
class Thing {
  constructor(shape, o = {}) {
    Object.assign(this, { shape, p: [0, 0, 0], t: [0, 0, 0], s: 1, a: 1, glow: 0, tint: [0.31, 0.61, 0.91], flow: 0, kids: [], shown: true, ghost: false }, o);
  }
  add(...kids) { this.kids.push(...kids); return this; }
  /* Where a point of this thing is on the stage (after the last place()). */
  where(p) { return M.point(this.w || M.one(), p); }
  place(m = M.one(), a = 1) {
    this.w = M.mul(m, M.pose(this.p, this.t, this.s));
    this.seen = this.shown ? a * this.a : 0;
    for (const k of this.kids) k.place(this.w, this.seen);
  }
}

/* A lead that is laid anew for every picture, because its ends move. */
class Lead extends Thing {
  constructor(r, surface, o = {}) { super(null, o); this.r = r; this.on = surface; this.seg = o.seg || 10; this.lay([[0, 0, 0], [0, 0, 1]]); }
  lay(points) {
    const s = new Shape().use(this.on);
    s.tube(points, this.r, this.seg);
    this.fresh = s; this.points = points;
    return this;
  }
}

/* ── the stage ───────────────────────────────────────────────────────────────── */
const SKY = 8, KEY_PX = 2048, SKY_PX = 768;

const VS = `#version 300 es
layout(location=0) in vec3 aP; layout(location=1) in vec3 aN; layout(location=2) in vec2 aU;
layout(location=3) in vec4 aC; layout(location=4) in vec4 aM;
uniform mat4 uW, uVP;
out vec3 vP, vN; out vec2 vU; out vec4 vC, vM;
void main(){ vec4 p=uW*vec4(aP,1.); vP=p.xyz; vN=mat3(uW)*aN; vU=aU; vC=aC; vM=aM; gl_Position=uVP*p; }`;

const LIGHT = `
precision highp float; precision highp int; precision highp sampler2DShadow; precision highp sampler2DArrayShadow;
uniform sampler2DShadow uKeyMap; uniform sampler2DArrayShadow uSkyMap;
uniform mat4 uKeyVP, uSkyVP[${SKY}]; uniform vec3 uKey, uSky[${SKY}], uEye; uniform float uSeed, uKeyWide;
in vec3 vP, vN; in vec2 vU; in vec4 vC, vM;
out vec4 o;
float noise(vec2 p){ return fract(52.9829189*fract(dot(p,vec2(.06711056,.00583715)))); }
const vec2 D[8]=vec2[8](vec2(-.326,-.406),vec2(-.840,-.074),vec2(-.696,.457),vec2(-.203,.621),vec2(.962,-.195),vec2(.473,-.480),vec2(.519,.767),vec2(.185,-.893));
float keyLight(vec3 P, vec3 N){
  vec4 q=uKeyVP*vec4(P+N*.35,1.); vec3 c=q.xyz*.5+.5; if(any(lessThan(c,vec3(0.)))||any(greaterThan(c,vec3(1.)))) return 1.;
  float a=6.2832*noise(gl_FragCoord.xy+uSeed*7.), s=0.; mat2 R=mat2(cos(a),sin(a),-sin(a),cos(a));
  for(int i=0;i<8;i++) s+=texture(uKeyMap,vec3(c.xy+R*D[i]*uKeyWide,c.z-.0006));
  return s/8.;
}
/* How much of the sky a point sees, and what light comes from there. */
vec4 skyLight(vec3 P, vec3 N){
  vec3 sum=vec3(0.); float open=0., all=0.;
  for(int i=0;i<${SKY};i++){
    float w=max(dot(N,uSky[i]),0.); all+=w;
    if(w>0.){ vec4 q=uSkyVP[i]*vec4(P+N*.6,1.); vec3 c=q.xyz*.5+.5;
      float s=0.; for(int k=0;k<4;k++) s+=texture(uSkyMap,vec4(c.xy+D[k*2]*.004,float(i),c.z-.0012));
      w*=s*.25; open+=w; sum+=w*mix(vec3(.62,.72,.92),vec3(1.05,1.02,.98),uSky[i].z*.5+.5); }
  }
  return vec4(sum/float(${SKY})*2.3, all>0.?open/all:1.);
}
float card(vec3 d, vec3 n, vec3 u, vec2 size, float soft){
  float k=dot(d,n); if(k<.02) return 0.; vec3 v=cross(n,u); vec2 q=abs(vec2(dot(d,u),dot(d,v))/k)-size;
  return smoothstep(soft,-soft,q.x)*smoothstep(soft,-soft,q.y);
}
/* The room that metal and gloss mirror: dark, with a large lamp above and two strips. */
vec3 room(vec3 d, float rough){
  float soft=.05+rough*1.1, keep=1./(1.+rough*1.6);
  vec3 c=mix(vec3(.16,.185,.22),vec3(.52,.56,.62),smoothstep(0.,1.,d.z));
  vec3 low=mix(vec3(.05,.058,.07),vec3(.25,.28,.33),smoothstep(-1.,0.,d.z));
  c=mix(low,c,smoothstep(-.12-rough*.4,.10+rough*.4,d.z));
  c+=vec3(2.6,2.55,2.45)*keep*card(d,normalize(vec3(.25,-.35,.9)),vec3(.963,0.,-.267),vec2(.62,.42),soft);
  c+=vec3(1.5,1.65,1.95)*keep*card(d,normalize(vec3(-.85,-.30,.35)),vec3(0.,0.,1.),vec2(.75,.30),soft);
  c+=vec3(1.9,1.8,1.6)*keep*card(d,normalize(vec3(.75,-.60,.28)),vec3(0.,0.,1.),vec2(.70,.22),soft);
  c+=vec3(1.3,1.35,1.5)*keep*card(d,normalize(vec3(.15,.95,.30)),vec3(0.,0.,1.),vec2(.55,.50),soft);
  return c;
}
vec3 tone(vec3 x){ return clamp((x*(2.51*x+.03))/(x*(2.43*x+.59)+.14),0.,1.); }
vec3 lit(vec3 base, vec3 N, vec3 P, float rough, float metal){
  vec3 V=normalize(uEye-P), H=normalize(V+uKey), F0=mix(vec3(.04),base,metal);
  float nv=max(dot(N,V),.001), nl=max(dot(N,uKey),0.), nh=max(dot(N,H),0.), vh=max(dot(V,H),0.);
  float a=max(rough*rough,.02), d=nh*nh*(a*a-1.)+1., D0=a*a/(3.14159*d*d), k=(rough+1.)*(rough+1.)/8.;
  float G=nl/(nl*(1.-k)+k)*nv/(nv*(1.-k)+k); vec3 F=F0+(1.-F0)*pow(1.-vh,5.);
  float sh=nl>0.?keyLight(P,N):0.; vec4 sky=skyLight(P,N);
  vec3 c=base*(1.-metal)*(nl*sh*vec3(1.55,1.49,1.38)+sky.rgb*.62+vec3(.045,.05,.06)*(1.-.5*N.z));
  c+=D0*G*F/(4.*nl*nv+.001)*nl*sh*2.2;
  vec3 Fr=F0+(max(vec3(1.-rough),F0)-F0)*pow(1.-nv,5.);
  c+=room(reflect(-V,N),rough)*Fr*mix(.25,1.,sky.a);
  return c;
}`;

const FS = `#version 300 es
${LIGHT}
uniform sampler2D uTex; uniform float uA, uGlow, uFlow, uTime; uniform vec3 uTint;
void main(){
  if(uA<.999 && uA<=noise(gl_FragCoord.xy+uSeed*13.)) discard;
  vec3 N=normalize(vN); if(dot(N,uEye-vP)<0.) N=-N;
  vec3 base=pow(vC.rgb,vec3(2.2)); float rough=vM.r, metal=vM.g;
  if(vM.b>.5){ vec3 t=texture(uTex,vU).rgb; base=pow(t,vec3(2.2));
    float gold=smoothstep(.22,.36,t.r-t.b)*smoothstep(.55,.7,t.r); metal=max(metal,gold*.85); rough=mix(rough,.34,gold); }
  vec3 c=lit(base,N,vP,rough,metal);
  c=mix(c,base*1.9+c*.35,vC.a);                                        // a lit screen, or a lamp
  float rim=pow(1.-max(dot(N,normalize(uEye-vP)),0.),2.);
  c+=uTint*uTint*uGlow*(.35+1.6*rim);
  if(uFlow>0.){ float k=fract(vU.x/uFlow-uTime); c+=uTint*uTint*3.2*smoothstep(.72,.97,k)*smoothstep(1.,.985,k); }
  o=vec4(tone(c),1.);
}`;

/* The table everything stands on: it takes the shadows, and fades into the background. */
const FLOOR_FS = `#version 300 es
${LIGHT}
uniform vec3 uBack, uMid; uniform float uWide;
void main(){
  float d=length(vP.xy-uMid.xy)/uWide; float fade=smoothstep(.25,1.,d);
  float nl=max(uKey.z,0.); vec4 sky=skyLight(vP,vec3(0.,0.,1.)); float sh=keyLight(vP,vec3(0.,0.,1.));
  vec3 c=vec3(.0215,.0262,.0345)*(nl*sh*1.45+sky.rgb*.95);
  vec3 V=normalize(uEye-vP); c+=room(reflect(-V,vec3(0.,0.,1.)),.8)*.006*sky.a;
  o=vec4(mix(tone(c),uBack,fade),1.);
}`;

const DEPTH_FS = `#version 300 es
precision highp float; void main(){}`;

/* A case that is looked through: clear where it faces us, denser towards its edges. */
const GHOST_FS = `#version 300 es
precision highp float; uniform vec3 uEye, uTint; uniform float uA; in vec3 vP, vN; in vec2 vU; in vec4 vC, vM; out vec4 o;
void main(){ float f=1.-abs(dot(normalize(vN),normalize(uEye-vP))); float a=uA*(.035+.20*f*f); o=vec4(uTint*uTint*a,a*.55); }`;
const LINE_VS = `#version 300 es
layout(location=0) in vec3 aA; layout(location=1) in vec3 aB; layout(location=2) in vec2 aK;
uniform mat4 uW, uVP; uniform vec2 uPx; uniform float uThick;
void main(){ vec4 a=uVP*uW*vec4(aA,1.), b=uVP*uW*vec4(aB,1.);
  if(a.w<.1||b.w<.1){ gl_Position=vec4(2.,2.,2.,1.); return; }
  vec2 d=normalize((b.xy/b.w-a.xy/a.w)*uPx+1e-6), n=vec2(-d.y,d.x); vec4 p=mix(a,b,aK.x);
  p.xy+=n*aK.y*uThick/uPx*p.w; gl_Position=p; }`;
const LINE_FS = `#version 300 es
precision highp float; uniform vec3 uTint; uniform float uA; out vec4 o; void main(){ o=vec4(uTint*uTint*uA,uA*.6); }`;

const END_VS = `#version 300 es
out vec2 vU; void main(){ vU=vec2((gl_VertexID<<1)&2,gl_VertexID&2); gl_Position=vec4(vU*2.-1.,0.,1.); }`;
const END_FS = `#version 300 es
precision highp float; uniform sampler2D uTex; uniform float uOf; in vec2 vU; out vec4 o;
void main(){ vec3 c=max(texture(uTex,vU).rgb/uOf,0.); vec2 q=vU-.5; c*=1.-dot(q,q)*.42; c=pow(c,vec3(1./2.2));
  float n=fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(.06711056,.00583715))))+fract(52.9829189*fract(dot(gl_FragCoord.yx+17.,vec2(.06711056,.00583715))))-1.;
  o=vec4(c+n/255.,1.); }`;

class Stage {
  constructor(canvas) {
    const gl = this.gl = canvas.getContext("webgl2", { antialias: false, alpha: false, preserveDrawingBuffer: true, powerPreference: "high-performance" });
    if (!gl) throw new Error("this browser has no WebGL 2");
    this.canvas = canvas;
    this.fine = gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float");
    const wide = gl.getExtension("EXT_texture_filter_anisotropic");
    this.aniso = wide && [wide.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(8, gl.getParameter(wide.MAX_TEXTURE_MAX_ANISOTROPY_EXT))];
    this.solid = this.program(VS, FS); this.floor = this.program(VS, FLOOR_FS); this.dark = this.program(VS, DEPTH_FS);
    this.ghost = this.program(VS, GHOST_FS); this.line = this.program(LINE_VS, LINE_FS); this.end = this.program(END_VS, END_FS);
    this.keyMap = this.shadow(gl.TEXTURE_2D, KEY_PX); this.skyMap = this.shadow(gl.TEXTURE_2D_ARRAY, SKY_PX);
    this.shadowTo = gl.createFramebuffer();
    this.plain = this.picture(Object.assign(document.createElement("canvas"), { width: 1, height: 1 }));
    const s = new Shape().use(paint("#000000"));
    s.quad(s.v([-1, -1, 0], [0, 0, 1]), s.v([1, -1, 0], [0, 0, 1]), s.v([1, 1, 0], [0, 0, 1]), s.v([-1, 1, 0], [0, 0, 1]));
    this.table = s;
    this.back = [0.0066, 0.0085, 0.0118];
    this.size = [0, 0];
  }

  program(vs, fs) {
    const gl = this.gl, p = gl.createProgram();
    for (const [kind, text] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(kind);
      gl.shaderSource(s, text); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    const u = {};
    for (let k = 0; k < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); k++) {
      const name = gl.getActiveUniform(p, k).name;
      u[name.replace("[0]", "")] = gl.getUniformLocation(p, name);
    }
    return { p, u };
  }

  shadow(kind, px) {
    const gl = this.gl, t = gl.createTexture();
    gl.bindTexture(kind, t);
    if (kind === gl.TEXTURE_2D) gl.texStorage2D(kind, 1, gl.DEPTH_COMPONENT24, px, px);
    else gl.texStorage3D(kind, 1, gl.DEPTH_COMPONENT24, px, px, SKY);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE],
      [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]])
      gl.texParameteri(kind, k, v);
    return t;
  }

  picture(image) {
    const gl = this.gl, t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    if (this.aniso) gl.texParameterf(gl.TEXTURE_2D, ...this.aniso);
    return t;
  }

  /* Puts a shape onto the graphics card, once.  A lead's comes anew each time, into the same place. */
  load(s, into) {
    const gl = this.gl, n = s.f.length / 8, data = new ArrayBuffer(n * 40), f = new Float32Array(data), b = new Uint8Array(data);
    for (let k = 0; k < n; k++) {
      for (let j = 0; j < 8; j++) f[k * 10 + j] = s.f[k * 8 + j];
      for (let j = 0; j < 8; j++) b[k * 40 + 32 + j] = s.b[k * 8 + j];
    }
    const g = into || { vao: gl.createVertexArray(), v: gl.createBuffer(), i: gl.createBuffer() };
    gl.bindVertexArray(g.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, g.v); gl.bufferData(gl.ARRAY_BUFFER, data, into ? gl.DYNAMIC_DRAW : gl.STATIC_DRAW);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g.i); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(s.i), into ? gl.DYNAMIC_DRAW : gl.STATIC_DRAW);
    if (!into) {
      [[3, gl.FLOAT, false, 0], [3, gl.FLOAT, false, 12], [2, gl.FLOAT, false, 24], [4, gl.UNSIGNED_BYTE, true, 32], [4, gl.UNSIGNED_BYTE, true, 36]]
        .forEach(([c, t, norm, at], k) => { gl.enableVertexAttribArray(k); gl.vertexAttribPointer(k, c, t, norm, 40, at); });
    }
    gl.bindVertexArray(null);
    g.n = s.i.length;
    return g;
  }

  /* A case's edges, as lines of an even thickness whatever the distance. */
  loadLines(pairs) {
    const gl = this.gl, g = { vao: gl.createVertexArray(), n: pairs.length / 6, v: gl.createBuffer(), i: gl.createBuffer() };
    gl.bindVertexArray(g.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, g.v);
    gl.bufferData(gl.ARRAY_BUFFER, pairs, gl.STATIC_DRAW);
    for (const [k, at] of [[0, 0], [1, 12]]) { gl.enableVertexAttribArray(k); gl.vertexAttribPointer(k, 3, gl.FLOAT, false, 24, at); gl.vertexAttribDivisor(k, 1); }
    gl.bindBuffer(gl.ARRAY_BUFFER, g.i);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, -1, 1, -1, 1, 1, 0, -1, 1, 1, 0, 1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 2, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);
    return g;
  }

  /* Gives back what a scene holds on the graphics card.  lost: the card has forgotten it by itself. */
  drop(root, lost = false) {
    const gl = this.gl, free = g => { if (g && !lost) { gl.deleteVertexArray(g.vao); gl.deleteBuffer(g.v); gl.deleteBuffer(g.i); } };
    const go = t => {
      const s = t.shape;
      if (s) { free(s.gpu); free(s.edge); if (s.tex && !lost) gl.deleteTexture(s.tex); s.gpu = s.edge = s.tex = null; }
      else free(t.gpu);
      t.gpu = null; t.kids.forEach(go);
    };
    go(root);
  }

  fit(w, h) {
    if (this.size[0] === w && this.size[1] === h) return;
    const gl = this.gl;
    this.size = [w, h];
    if (this.canvas.width !== w) this.canvas.width = w;
    if (this.canvas.height !== h) this.canvas.height = h;
    for (const k of ["msTo", "oneTo", "sumTo"]) { if (this[k]) gl.deleteFramebuffer(this[k]); this[k] = gl.createFramebuffer(); }
    for (const k of ["msC", "msZ"]) { if (this[k]) gl.deleteRenderbuffer(this[k]); this[k] = gl.createRenderbuffer(); }
    for (const k of ["one", "sum"]) if (this[k]) gl.deleteTexture(this[k]);
    const fmt = this.fine ? gl.RGBA16F : gl.RGBA8, samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES));
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.msTo);
    gl.bindRenderbuffer(gl.RENDERBUFFER, this.msC); gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, fmt, w, h);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, this.msC);
    gl.bindRenderbuffer(gl.RENDERBUFFER, this.msZ); gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, w, h);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, this.msZ);
    for (const [to, name] of [[this.oneTo, "one"], [this.sumTo, "sum"]]) {
      const t = this[name] = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t); gl.texStorage2D(gl.TEXTURE_2D, 1, fmt, w, h);
      for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, k, gl.NEAREST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, to);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    }
  }

  /* All that is to be drawn, flat. */
  collect(root) {
    const solid = [], clear = [], go = t => {
      if (t.seen <= 0.002) return;
      if (t.fresh) { t.gpu = this.load(t.fresh, t.gpu); t.fresh = null; }
      if (t.shape && !t.gpu) {
        t.gpu = t.shape.gpu || (t.shape.gpu = this.load(t.shape));
        if (t.shape.lines && !t.shape.edge) t.shape.edge = this.loadLines(t.shape.lines);
      }
      if (t.shape && t.shape.picture && !t.shape.tex) t.shape.tex = this.picture(t.shape.picture);
      if (t.gpu) (t.ghost ? clear : solid).push(t);
      t.kids.forEach(go);
    };
    go(root);
    return { solid, clear };
  }

  /* few: on a slow device only so many of the sky's shadow maps are made anew for a picture, in turn. */
  shadows(solid, mid, wide, jitter, few = SKY) {
    const gl = this.gl;
    const from = (d, r) => M.mul(M.box(r, 1, r * 6), M.look(add(mid, mul(d, r * 3)), mid, Math.abs(d[2]) > 0.98 ? [0, 1, 0] : [0, 0, 1]));
    gl.useProgram(this.dark.p); gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadowTo);
    gl.drawBuffers([gl.NONE]); gl.enable(gl.DEPTH_TEST); gl.disable(gl.BLEND); gl.depthMask(true);
    gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1.5, 2);
    const cast = vp => {
      gl.clear(gl.DEPTH_BUFFER_BIT); gl.uniformMatrix4fv(this.dark.u.uVP, false, vp);
      for (const t of solid) if (t.seen > 0.5) { gl.uniformMatrix4fv(this.dark.u.uW, false, t.w); gl.bindVertexArray(t.gpu.vao); gl.drawElements(gl.TRIANGLES, t.gpu.n, gl.UNSIGNED_INT, 0); }
    };
    this.key = unit(add([0.42, -0.5, 0.95], mul(jitter.key, 0.16)));
    this.keyVP = from(this.key, wide);
    gl.viewport(0, 0, KEY_PX, KEY_PX);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, this.keyMap, 0);
    cast(this.keyVP);
    if (!this.skyVP || few >= SKY) { this.sky = []; this.skyVP = []; few = SKY; this.turn = 0; }
    gl.viewport(0, 0, SKY_PX, SKY_PX);
    for (let j = 0; j < few; j++) {                       // spread evenly over the half above, and a little below
      const k = (this.turn + j) % SKY;
      const z = 0.97 - (k + 0.5) / SKY * 0.92, a = k * 2.39996 + jitter.sky * 6.2832 + 0.4, r = Math.sqrt(1 - z * z);
      const d = [r * Math.cos(a), r * Math.sin(a), z];
      const vp = from(d, wide); d.forEach((v, i) => { this.sky[3 * k + i] = v; }); vp.forEach((v, i) => { this.skyVP[16 * k + i] = v; });
      gl.framebufferTextureLayer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, this.skyMap, 0, k);
      cast(vp);
    }
    this.turn = (this.turn + few) % SKY;
    gl.disable(gl.POLYGON_OFFSET_FILL);
  }

  pass(list, cam, view, seed, time) {
    const gl = this.gl, [w, h] = this.size;
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.msTo); gl.drawBuffers([gl.COLOR_ATTACHMENT0]);
    gl.viewport(0, 0, w, h); gl.clearColor(...this.back, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, this.keyMap);
    gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.skyMap);
    gl.activeTexture(gl.TEXTURE0);
    const common = pr => {
      gl.useProgram(pr.p); const u = pr.u;
      gl.uniformMatrix4fv(u.uVP, false, view.vp); gl.uniform3fv(u.uEye, view.eye);
      gl.uniform1i(u.uKeyMap, 1); gl.uniform1i(u.uSkyMap, 2); gl.uniform1i(u.uTex, 0);
      gl.uniformMatrix4fv(u.uKeyVP, false, this.keyVP); gl.uniformMatrix4fv(u.uSkyVP, false, this.skyVP);
      gl.uniform3fv(u.uKey, this.key); gl.uniform3fv(u.uSky, this.sky); gl.uniform1f(u.uSeed, seed); gl.uniform1f(u.uKeyWide, 0.0016);
      return u;
    };
    let u = common(this.floor);
    const wide = cam.wide * 7;
    if (!this.tableGpu) this.tableGpu = this.load(this.table);
    gl.uniformMatrix4fv(u.uW, false, M.pose([cam.mid[0], cam.mid[1], cam.table], [0, 0, 0], wide));
    gl.uniform3fv(u.uBack, this.back); gl.uniform3fv(u.uMid, cam.mid); gl.uniform1f(u.uWide, cam.wide * 4.2);
    gl.bindVertexArray(this.tableGpu.vao); gl.drawElements(gl.TRIANGLES, 6, gl.UNSIGNED_INT, 0);

    u = common(this.solid);
    gl.uniform1f(u.uTime, time);
    for (const t of list.solid) {
      gl.uniformMatrix4fv(u.uW, false, t.w); gl.uniform1f(u.uA, t.seen); gl.uniform1f(u.uGlow, t.glow); gl.uniform3fv(u.uTint, t.tint); gl.uniform1f(u.uFlow, t.flow);
      gl.bindTexture(gl.TEXTURE_2D, (t.shape && t.shape.tex) || this.plain);
      gl.bindVertexArray(t.gpu.vao); gl.drawElements(gl.TRIANGLES, t.gpu.n, gl.UNSIGNED_INT, 0);
    }
    if (list.clear.length) {
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false);
      u = common(this.ghost);
      for (const t of list.clear) {
        gl.uniformMatrix4fv(u.uW, false, t.w); gl.uniform1f(u.uA, t.seen); gl.uniform3fv(u.uTint, t.tint);
        gl.bindVertexArray(t.gpu.vao); gl.drawElements(gl.TRIANGLES, t.gpu.n, gl.UNSIGNED_INT, 0);
      }
      gl.useProgram(this.line.p); u = this.line.u;
      gl.uniformMatrix4fv(u.uVP, false, view.vp); gl.uniform2f(u.uPx, w / 2, h / 2); gl.uniform1f(u.uThick, Math.max(0.6, h / 1500));
      for (const t of list.clear) if (t.shape.edge) {
        gl.uniformMatrix4fv(u.uW, false, t.w); gl.uniform1f(u.uA, t.seen * 0.34); gl.uniform3fv(u.uTint, t.tint);
        gl.bindVertexArray(t.shape.edge.vao); gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, t.shape.edge.n);
      }
      gl.depthMask(true); gl.disable(gl.BLEND);
    }
    gl.bindVertexArray(null);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.msTo); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.oneTo);
    gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
  }

  /* cam: { eye, at, fov, mid, wide, table }.  mid and wide are the ball that holds everything
     shown.  times: one picture is the average of this many, and keep says how many of them it
     has already; soft: how far out of focus. */
  draw(root, cam, { time = 0, times = 1, soft = 0, pose = null, keep = 0, few } = {}) {
    const gl = this.gl, [w, h] = this.size;
    for (let k = keep; k < keep + times; k++) {
      const r = s => { const x = Math.sin((k + 1) * 12.9898 + s * 78.233) * 43758.5453; return x - Math.floor(x); };
      const many = times > 1 || keep > 0;
      if (pose) pose((k - keep + 0.5) / times);
      root.place();
      const list = this.collect(root);
      const jitter = many ? { sky: r(1), key: [r(2) * 2 - 1, r(3) * 2 - 1, 0] } : { sky: 0, key: [0, 0, 0] };
      this.shadows(list.solid, cam.mid, cam.wide, jitter, few);
      let eye = cam.eye, P = M.lens(cam.fov, w / h, Math.max(1, cam.wide * 0.02), cam.wide * 30);
      if (many) { P = P.slice(); P[8] = (r(4) * 2 - 1) / w; P[9] = (r(5) * 2 - 1) / h; }
      if (many && soft) {
        const f = unit(sub(cam.at, eye)), x = unit(cross(f, [0, 0, 1])), y = cross(x, f), a = r(6) * 6.2832, q = Math.sqrt(r(7)) * soft;
        eye = add(eye, add(mul(x, Math.cos(a) * q), mul(y, Math.sin(a) * q)));
      }
      const view = { eye, vp: M.mul(P, M.look(eye, cam.at)) };
      this.pass(list, cam, view, many ? k : 0, time);
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.sumTo); gl.viewport(0, 0, w, h);
      gl.disable(gl.DEPTH_TEST);
      if (k === 0) { gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); }
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
      this.copy(this.one, 1, true);
      gl.disable(gl.BLEND);
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, w, h);
    this.copy(this.sum, keep + times, false);
    gl.enable(gl.DEPTH_TEST);
  }

  copy(tex, of, raw) {
    const gl = this.gl;
    if (raw && !this.add) this.add = this.program(END_VS, `#version 300 es
precision highp float; uniform sampler2D uTex; in vec2 vU; out vec4 o; void main(){ o=texture(uTex,vU); }`);
    const pr = raw ? this.add : this.end;
    gl.useProgram(pr.p); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(pr.u.uTex, 0);
    if (!raw) gl.uniform1f(pr.u.uOf, of);
    if (!this.none) this.none = gl.createVertexArray();
    gl.bindVertexArray(this.none); gl.drawArrays(gl.TRIANGLES, 0, 3); gl.bindVertexArray(null);
  }
}

/* A point of the stage in the picture: x and y from 0 to 1 from the top left, and how far. */
function project(cam, aspect, p) {
  const v = M.point(M.look(cam.eye, cam.at), p), t = 1 / Math.tan(cam.fov * RAD / 2);
  return [0.5 + v[0] * t / aspect / -v[2] / 2, 0.5 - v[1] * t / -v[2] / 2, -v[2]];
}

return { M, Shape, Thing, Lead, Stage, paint, roundRect, ring, curve, project, add, sub, mul, dot, cross, len, unit, mix, clamp, RAD };
})();
