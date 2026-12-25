#pragma once
/*
 * web_app.h — Mobile control web app, served by the hub over HTTP.
 *
 * Served at http://192.168.4.1/  once the phone connects to the hub's WiFi.
 * (The WebSocket below uses location.hostname, so it follows whatever IP the
 *  page was loaded from — no hard-coded address to keep in sync.)
 *
 * It shows the cameras of one location, up to five (locations.h).  Which location, it
 * asks once, and the browser remembers.
 *
 * Portrait  : camera select, 10 position buttons, SET / EDIT / E-STOP
 * Landscape : camera select + E-STOP bar, dual virtual joysticks
 *               Left  joystick → SLIDER (X) / ZOOM (Y)
 *               Right joystick → PAN   (X) / TILT (Y)
 * A camera's button, held: Home Zoom, Home Slider and Ref 0/0 for that camera
 *
 * Position slot coordinates are stored on the Teensy (volatile RAM).
 * The web app only tracks three slot states per position:
 *   empty / stored / at-stored-position
 * These come from slot_occupied_mask / slot_at_mask in every STATUS packet.
 * Recall sends CMD_GOTO_SLOT (slot index only) — no coordinates needed.
 *
 * Position labels are stored in browser localStorage.
 */

static const char WEB_APP_HTML[] PROGMEM = R"rawhtml(
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>CamMount</title>
<style>
:root {
  --cam-color: #A5D6A7;   /* bright accent — updated by JS; used by arc indicators */
  --cam-bg:    #1B3A1D;   /* dark tile colour — updated by JS; used by pos-btn fill */
  --bg:       #121212;
  --surf:     #1e1e1e;
  --surf2:    #2a2a2a;
  --border:   #333;
  --text:     #e0e0e0;
  --dim:      #777;
  --blue:     #1565c0;
  --blue-lit: #2196f3;
  --orange:   #e65100;
  --red:      #b71c1c;
  --red-lit:  #ef5350;
  --green:    #388e3c;
  --green-lit:#66bb6a;
  --yellow:   #ffc107;
  --stored:   #c3ced4;   /* a shot is stored here; the PC app's BORDER_STORED */
}
*{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent;}
html,body{width:100%;height:100%;overflow:hidden;background:var(--bg);color:var(--text);
  font-family:system-ui,sans-serif;touch-action:none;user-select:none;}

/* ---- views ---- */
/* viewport-fit=cover (see the meta tag) makes the page cover the WHOLE screen
   rather than letting iOS inset it to the safe area.  Added because a mount
   operator running this from the Home Screen — a standalone web app, no browser
   chrome — lost a band across the bottom of the landscape screen to an inset
   the page never got to use.  Without viewport-fit=cover that band is not
   unused page, it is outside the page entirely, so no amount of layout work
   inside could reclaim it.
   The insets then have to be honoured by hand, and NOT symmetrically:
     top         PORTRAIT puts the status bar and Dynamic Island here and they
                 sit OVER the page, so the first row must be padded clear or it
                 is simply unreadable — which is exactly what happened: the cam
                 bar came up underneath the clock and battery.  In landscape
                 this inset is 0, so the rule costs nothing there.
     left/right  the notch physically covers content, so pad it away
     bottom      the home indicator is a translucent bar over the top of the
                 app.  Background and layout may run underneath it; only
                 touch targets need to stay clear, which #gc-bottom does
                 below.  Padding it away here would give back exactly the
                 band this change exists to recover. */
.view{display:none;width:100%;height:100%;flex-direction:column;
  padding-top:env(safe-area-inset-top);
  padding-left:env(safe-area-inset-left);padding-right:env(safe-area-inset-right);}
.view.show{display:flex;}

/* ---- cam bar ---- */
.cam-bar{display:flex;flex-direction:row;gap:5px;padding:6px;
  background:var(--surf);border-bottom:1px solid var(--border);flex-shrink:0;}
.cam-btn{flex:1;padding:8px 2px;background:var(--surf2);border:1px solid var(--border);
  border-radius:6px;color:var(--text);font-size:12px;cursor:pointer;text-align:center;
  position:relative;line-height:1.3;}
.cam-btn.sel{background:var(--blue);border-color:var(--blue-lit);}
.cam-btn .dot{display:inline-block;width:6px;height:6px;border-radius:50%;
  background:var(--dim);margin-left:3px;vertical-align:middle;}
/* The camera's name — the hub's, up to 20 bytes — shortened with an ellipsis
   rather than stretching one button wider than its neighbours. */
.cam-btn .cam-nm{display:inline-block;max-width:calc(100% - 12px);overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;}
.cam-btn .dot.on{background:var(--green-lit);}
.cam-btn,#home-pop{-webkit-user-select:none;-webkit-touch-callout:none;}   /* they are held */
.cam-none{flex:1;align-self:center;padding:8px;font-size:12px;line-height:1.4;
  color:var(--dim);text-align:center;}
/* Run, in the PC app's colours: the armed Run button green; a camera whose
   run the MOUNT reports as going wears an amber border and reads "■ STOP". */
.run-btn.run-on{background:#1A3A1A;border-color:#4CAF50;color:#A5D6A7;}
.cam-btn.running{border:2px solid #FF9800;color:#FFF9C4;background:#3a2a00;}

/* ---- home: by a camera's button that is held ----
   The borders are those of the positions: green done, flashing yellow going on; and red, it
   found no end stop. */
#home-pop{position:fixed;z-index:44;display:none;flex-direction:column;gap:8px;width:210px;
  padding:10px;border:2px solid;border-radius:12px;box-shadow:0 6px 24px rgba(0,0,0,.6);}
#home-pop.show{display:flex;}
#home-name{font-size:13px;font-weight:700;text-align:center;line-height:1.3;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.home-btn{min-height:clamp(40px,13vh,56px);border:5px solid var(--border);border-radius:10px;
  background:var(--surf2);color:var(--text);font-size:16px;font-weight:600;cursor:pointer;}
.home-btn:active{background:var(--bg);}
.home-btn:disabled{color:#555;}
.home-btn.done{border-color:var(--green-lit);}
.home-btn.busy{border-color:var(--yellow);box-shadow:0 0 8px rgba(255,193,7,.5);}
.home-btn.busy.flash-off{border-color:var(--surf2);box-shadow:none;}
.home-btn.failed{border-color:var(--red-lit);}
#home-ref{margin-top:8px;}                      /* apart: it is not a homing */
/* While it is open, a press beside it closes it and does nothing else: what is under it
   moves cameras.  But the E-STOP works, and so do the other cameras' buttons. */
body.home-open{-webkit-user-select:none;}
body.home-open .view *{pointer-events:none !important;}
body.home-open .view .cam-btn:not(.held),
body.home-open .view #btn-estop-p,body.home-open .view #btn-estop-l,
body.home-open .view #gc-estop,body.home-open .view #btn-estop-ext{pointer-events:auto !important;}

/* ---- on air (red) and on preview (green): shared/on_air.h ----
   Round everything that stands for one camera, and round the whole of a phone
   screen for the camera it moves.  Red is the thicker one, so the two differ in
   more than their colour, and both are brighter than the red and the green round
   the positions.  Shadows and a frame on top: nothing moves when they come. */
.on-pvw{--air:#00e05a;--air-w:3px;}
.on-pgm{--air:#ff1a1a;--air-w:5px;}
.cam-btn.on-pvw,.cam-btn.on-pgm,
.camc-pick button.on-pvw,.camc-pick button.on-pgm{
  box-shadow:inset 0 0 0 var(--air-w) var(--air);}
.ext-pos-row.on-pvw,.ext-pos-row.on-pgm{border-radius:5px;
  box-shadow:0 0 0 var(--air-w) var(--air);}
.camc-row.on-pvw,.camc-row.on-pgm{box-shadow:0 0 0 var(--air-w) var(--air);}
#air-frame{display:none;position:fixed;inset:0;z-index:46;pointer-events:none;}
#air-frame.on-pvw,#air-frame.on-pgm{display:block;
  border:calc(var(--air-w) + 2px) solid var(--air);}
#cam-sheet.show ~ #air-frame{display:none;}   /* all the cameras, not the chosen one */

/* ---- portrait position grid ---- */
/* Grid keeps its natural (2-row) height and never shrinks, so the position
   buttons are always fully visible; the joystick area below flexes instead.
   Fixes the top row being clipped in mobile Safari, where the toolbar leaves
   less height than standalone (home-screen) mode. */
.pos-grid{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;padding:8px;
  flex:0 0 auto;align-content:start;overflow-y:auto;background:var(--cam-bg);}
/* As on the PC app: thin and white, a shot is stored here; thick and coloured, the mount is
   there or on its way.  Red is for the camera on air and nothing else in the grid.
   What a border gains its padding loses, so that a name stays where it is. */
.pos-btn{aspect-ratio:1;background:var(--surf2);border:3px solid var(--border);
  border-radius:8px;color:var(--dim);font-size:11px;cursor:pointer;
  display:flex;align-items:center;justify-content:center;
  text-align:center;padding:7px;line-height:1.2;word-break:break-word;position:relative;}
.pos-btn.at-pos,.pos-btn.moving-to,.pos-btn.la-active,.pos-btn.la-moving,.pos-btn.la-done{
  border-width:6px;padding:4px;}
.pos-btn.stored   {color:var(--text);border-color:var(--stored);}
.pos-btn.at-pos   {border-color:var(--green-lit);box-shadow:0 0 6px rgba(102,187,106,.4);}
.pos-btn.moving-to{color:var(--text);border-color:var(--yellow);box-shadow:0 0 8px rgba(255,193,7,.5);}
.pos-btn.moving-to.flash-off{border-color:var(--surf2);box-shadow:none;}
.pos-btn.set-mode    {border-color:var(--orange);color:var(--text);}
.pos-btn.edit-mode   {border-color:#888;color:var(--text);}
.pos-btn.la-subject  {color:var(--dim);}
.pos-btn.la-stored   {border-color:var(--stored);color:var(--text);}
.pos-btn.la-active   {border-color:var(--green-lit);color:var(--text);box-shadow:0 0 6px rgba(102,187,106,.4);}
.pos-btn.la-arrow    {font-size:18px;color:var(--text);border-color:var(--border);}
.pos-btn.la-arrow.la-moving           {border-color:var(--yellow);box-shadow:0 0 4px rgba(255,193,7,.4);}
.pos-btn.la-arrow.la-moving.flash-off {border-color:var(--border);box-shadow:none;}
.pos-btn.la-arrow.la-done             {border-color:var(--green-lit);box-shadow:0 0 6px rgba(102,187,106,.4);}
.ext-pcell.la-arrow.la-moving         {border-color:var(--yellow);}
.ext-pcell.la-arrow.la-done           {border-color:var(--green-lit);}

/* ---- subject calibration bottom-sheet ---- */
#calib-sheet{position:fixed;inset:0;background:rgba(0,0,0,.65);
  display:none;flex-direction:column;align-items:stretch;justify-content:flex-end;z-index:50;}
#calib-sheet.show{display:flex;}
#calib-card{background:var(--surf);border-radius:14px 14px 0 0;padding:20px 16px 32px;
  border-top:1px solid var(--border);}
#calib-title{font-size:15px;font-weight:600;margin-bottom:6px;color:var(--text);}
#calib-detail{font-size:12px;color:var(--dim);margin-bottom:18px;line-height:1.6;}
.calib-btns{display:flex;gap:8px;}
.calib-btn{flex:1;padding:14px 4px;border-radius:8px;border:1px solid var(--border);
  font-size:14px;font-weight:600;cursor:pointer;background:var(--surf2);color:var(--text);}
#calib-set-btn{background:var(--blue);border-color:var(--blue-lit);}
#calib-cancel-btn.ok{background:var(--green);border-color:var(--green-lit);color:#fff;}

/* ---- Config: its two pages, and the second one, Mounts ---- */
#ext-page-config{touch-action:pan-x pan-y;}
.cfg-pages{display:flex;gap:4px;justify-content:center;flex-shrink:0;}
.cfg-pages button{padding:6px 20px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:12px;font-weight:500;cursor:pointer;}
.cfg-pages button.active{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
#cfg-mounts{display:none;gap:16px 40px;justify-content:center;align-items:start;
  grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),560px));}
#cfg-mounts.show{display:grid;}
#ext-config-cams.hide{display:none;}
#cfg-hold{margin:0;text-align:center;text-wrap:balance;flex-shrink:0;}
.loc-tabs{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px;}
.loc-tabs button{height:40px;padding:0 16px;border-radius:8px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:13px;font-weight:600;cursor:pointer;}
.loc-tabs button.active{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.loc-tabs button.add{background:transparent;border-style:dashed;}
.loc-line{display:flex;align-items:center;gap:8px;margin-bottom:12px;min-height:44px;
  font-size:13px;color:var(--text);}
.loc-line[hidden]{display:none;}
.loc-line>span:first-child{width:92px;flex-shrink:0;line-height:1.3;}
.loc-line input[type=text],.loc-cams input{background:var(--surf2);
  border:1px solid var(--border);border-radius:8px;color:var(--text);font-size:16px;
  height:44px;min-width:0;user-select:text;-webkit-user-select:text;}
.loc-line input[type=text]{flex:1;padding:0 12px;}
.loc-line label{flex:1;display:flex;align-items:center;gap:10px;min-height:44px;}
.loc-line input[type=checkbox]{width:22px;height:22px;accent-color:var(--blue-lit);}
.loc-cams{display:grid;grid-template-columns:92px repeat(5,minmax(0,1fr));gap:8px;
  align-items:center;margin-bottom:12px;font-size:13px;}
.loc-cams b{font-size:12px;text-align:center;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;}
.loc-cams input{width:100%;text-align:center;-moz-appearance:textfield;}
.loc-cams input::-webkit-inner-spin-button,
.loc-cams input::-webkit-outer-spin-button{-webkit-appearance:none;margin:0;}
@media (max-width:639px){
  .loc-line>span:first-child{width:62px;}
  .loc-cams{grid-template-columns:62px repeat(5,minmax(0,1fr));gap:6px;}
}
.loc-line input[type=text]:focus,.loc-cams input:focus{outline:1px solid var(--blue-lit);
  border-color:var(--blue-lit);}
.loc-line input[type=text]:disabled,.loc-cams input:disabled{opacity:.35;}
.loc-line>#loc-state{flex:1;width:auto;line-height:1.4;}
.mnt-where{font-size:13px;font-weight:600;color:var(--dim);margin:18px 0 8px;}
.mnt-wrap{max-width:560px;width:100%;}
.mnt-h{font-size:16px;font-weight:600;color:var(--text);margin:4px 0 8px;}
.mnt-note{font-size:12px;color:var(--dim);line-height:1.6;margin:0 0 16px;}
.mnt-row{display:flex;align-items:center;gap:10px;padding:12px;margin-bottom:8px;
  background:var(--surf);border:1px solid var(--border);border-radius:10px;}
.mnt-dot{width:12px;height:12px;border-radius:50%;flex-shrink:0;}
.mnt-cam{font-weight:600;color:var(--text);font-size:14px;min-width:64px;max-width:120px;
  flex-shrink:0;}
.mnt-cam small{display:block;font-size:11px;font-weight:400;color:var(--dim);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.mnt-mid{flex:1;min-width:0;display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;}
.mnt-mac{flex:1 0 auto;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px;color:var(--text);}
.mnt-mac.un{color:var(--dim);font-family:inherit;font-style:italic;}
.mnt-forget{padding:8px 16px;border-radius:8px;border:1px solid var(--red);
  background:transparent;color:var(--red);font-size:13px;font-weight:600;cursor:pointer;}
.mnt-forget:active{background:var(--red);color:#fff;}
.mnt-forget-sp{width:1px;}
/* Route badge: quiet, because it is context for the RSSI rather than a
   fault.  A mount reads -40 with a satellite beside it and -85 without,
   and this is the only thing on screen that says which. */
.mnt-via{font-size:11px;font-weight:600;letter-spacing:.04em;color:var(--dim);
  border:1px solid var(--dim);border-radius:6px;padding:3px 7px;
  white-space:nowrap;flex-shrink:0;}
/* ---- where this device is ---- */
/* With several locations the line that says "Connected to hub" says which one this is,
   looks like the buttons beside it, and asks when tapped. */
.place.pick{padding:5px 10px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--text);font-size:11px;cursor:pointer;}
.place.pick span:last-child::after,#ext-place::after{content:' \25BE';color:var(--dim);}
#ext-place{color:var(--text);max-width:150px;overflow:hidden;text-overflow:ellipsis;}
#place-sheet{position:fixed;inset:0;background:rgba(0,0,0,.75);display:none;
  align-items:center;justify-content:center;z-index:55;padding:16px;}
#place-sheet.show{display:flex;}
#place-card{background:var(--surf);border:1px solid var(--border);border-radius:14px;
  padding:20px 18px;max-width:420px;width:100%;}
#place-card h2{font-size:18px;font-weight:600;color:var(--text);margin-bottom:6px;}
.place-btn{display:block;width:100%;min-height:60px;margin-top:10px;padding:8px 14px;
  border-radius:10px;border:1px solid var(--border);background:var(--surf2);
  color:var(--text);text-align:left;font-size:16px;cursor:pointer;}
.place-btn.on{border-color:var(--blue-lit);}
.place-btn small{display:block;margin-top:2px;font-size:12px;color:var(--dim);}
/* ---- pairing-conflict sheet (shows over any page, like the hub display) ---- */
#pair-sheet{position:fixed;inset:0;background:rgba(0,0,0,.7);display:none;
  flex-direction:column;align-items:center;justify-content:center;z-index:60;padding:16px;}
#pair-card{background:var(--surf);border:2px solid var(--red);border-radius:14px;
  padding:20px 18px;max-width:460px;width:100%;}
#pair-title{font-size:16px;font-weight:700;color:var(--red);margin-bottom:10px;}
#pair-detail{font-size:13px;color:var(--text);margin-bottom:20px;line-height:1.6;}
.pair-btns{display:flex;gap:8px;}
.pair-btn{flex:1;padding:14px 4px;border-radius:8px;border:1px solid var(--border);
  font-size:14px;font-weight:600;cursor:pointer;background:var(--surf2);color:var(--text);}
.pair-btn.pair-replace{background:var(--red);border-color:var(--red);color:#fff;}

/* ---- portrait ctrl bar ---- */
.ctrl-bar{display:flex;gap:6px;padding:8px;background:var(--surf);
  border-top:1px solid var(--border);flex-shrink:0;}
.ctrl-btn{flex:1;padding:13px 4px;border-radius:8px;border:1px solid var(--border);
  font-size:13px;font-weight:600;cursor:pointer;background:var(--surf2);color:var(--text);}
.ctrl-btn.armed{background:var(--orange);border-color:var(--orange);color:#fff;}
.ctrl-btn.clear-armed{background:var(--red-lit);border-color:var(--red-lit);color:#fff;}
#btn-estop-p,#btn-estop-l{background:var(--red);border-color:var(--red);color:#fff;}
#btn-estop-p:active,#btn-estop-l:active{background:var(--red-lit);}

/* ---- status bar ---- */
/* The bottom bars carry the safe-area inset themselves rather than the .view
   doing it, so the BAR's background runs to the physical bottom edge while its
   contents stay above the home indicator.  Padding the view instead would leave
   the same dead band this change exists to remove — just tinted --bg rather
   than black.  max() so a device with no inset keeps the original padding. */
.stat-bar{padding:4px 8px max(4px,env(safe-area-inset-bottom)) 8px;
  background:var(--surf);border-top:1px solid var(--border);
  font-size:11px;color:var(--dim);text-align:center;flex-shrink:0;}
.ws-dot{display:inline-block;width:7px;height:7px;border-radius:50%;
  background:var(--red-lit);margin-right:5px;vertical-align:middle;}
.ws-dot.on{background:var(--green-lit);}

/* ---- landscape top bar ---- */
#l-top{display:flex;align-items:stretch;padding:5px 6px;gap:6px;
  background:var(--surf);border-bottom:1px solid var(--border);flex-shrink:0;}
#l-top .cam-bar{flex:1;padding:0;background:none;border:none;}
#btn-estop-l{padding:8px 14px;border-radius:6px;font-size:13px;border:none;
  white-space:nowrap;flex-shrink:0;}

/* ---- fullscreen button ---- */
#btn-fs{width:36px;height:36px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);cursor:pointer;flex-shrink:0;padding:0;
  display:flex;align-items:center;justify-content:center;}
#btn-fs.active{color:var(--blue-lit);border-color:var(--blue-lit);}

/* ---- landscape joystick area ---- */
#joy-area{flex:1;display:flex;flex-direction:column;justify-content:center;
  padding:6px 10px;gap:4px;overflow:hidden;background:var(--cam-bg);}
#arc-row{display:flex;flex-direction:row;justify-content:space-around;align-items:center;
  flex-shrink:0;padding:0 4px;}
.arc-cell{flex:1;display:flex;justify-content:center;}
#controls-row{display:flex;flex-direction:row;align-items:center;
  justify-content:space-around;gap:8px;overflow:hidden;}
.joy-panel{display:flex;flex-direction:column;align-items:center;
  gap:4px;flex:1;min-width:0;}
.joy-title{font-size:12px;color:var(--dim);letter-spacing:.05em;}
canvas.jc{display:block;touch-action:none;}
.joy-axes{display:flex;width:100%;justify-content:space-between;
  font-size:10px;color:var(--dim);padding:0 4px;}
canvas.arc-c{display:block;touch-action:none;}
/* ---- horizontal slider ---- */
.hsl-group{display:flex;flex-direction:column;align-items:center;gap:3px;width:100%;}
canvas.hsl-c{display:block;touch-action:none;}

/* ---- portrait joystick + sliders ---- */
#p-ctrl-area{display:flex;flex-direction:column;align-items:center;gap:6px;
  padding:8px;background:var(--surf);border-top:1px solid var(--border);
  flex:1 1 auto;min-height:0;overflow:hidden;justify-content:center;}

/* EDIT and E-STOP at the joystick's bottom corners.  The row itself lets
   touches through, so where it overlaps the stick's square only the two
   buttons are solid. */
.p-joy-btns{display:flex;justify-content:space-between;align-items:flex-end;width:100%;
  flex-shrink:0;position:relative;z-index:1;pointer-events:none;}
.p-joy-btns .ctrl-btn{flex:0 0 auto;padding:8px 14px;pointer-events:auto;}

/* ---- portrait speed dials ---- */
.dial-bar{display:flex;flex-direction:row;justify-content:center;align-items:center;
  gap:32px;padding:6px 8px;background:var(--surf);border-top:1px solid var(--border);
  flex-shrink:0;}
.dial-wrap{display:flex;flex-direction:column;align-items:center;gap:3px;
  cursor:pointer;-webkit-tap-highlight-color:transparent;}
.dial-wrap canvas{display:block;touch-action:none;}
.dial-lbl{font-size:10px;color:var(--dim);letter-spacing:.05em;text-transform:uppercase;}

/* ---- game-controller view ---- */
/* Cam buttons scale with the screen instead of being a fixed 34 px.
   On a phone held in landscape these are the most-hit targets on the page and
   they were the smallest thing on it, while the slot grid quietly absorbed
   every spare pixel — it is the only flex:1 child, so all slack went there.
   Sizing the padding in vh spends that height on the buttons instead, and
   keeps doing so on a bigger screen without another breakpoint.
   clamp() bounds both ends: never smaller than the old 8 px on a very short
   viewport, never so tall on a tablet that it crowds the grid. */
#gc-cam-bar .cam-btn{padding:clamp(8px,4.2vh,30px) 2px;}
.gc-pos-grid{grid-template-columns:repeat(10,minmax(0,84px));justify-content:center;
  flex:1 1 auto;align-content:center;}
#gc-ctrl-row{display:flex;flex-direction:row;justify-content:center;align-items:center;
  gap:22px;padding:6px 8px;background:var(--surf);border-top:1px solid var(--border);flex-shrink:0;}
#gc-ctrl-row .ctrl-btn{flex:0 0 auto;padding:14px 30px;font-size:14px;}
/* E-STOP lives in this bar, so the inset here is not cosmetic: without it the
   button would sit under the home indicator, where a press that misses becomes
   a swipe-up out of the app — on a live rig, at the exact moment somebody is
   reaching for the stop. */
#gc-bottom{display:flex;align-items:center;justify-content:space-between;gap:8px;
  padding:6px 10px max(6px,env(safe-area-inset-bottom)) 10px;
  background:var(--surf);border-top:1px solid var(--border);flex-shrink:0;
  font-size:11px;color:var(--dim);}
/* MOVE and RUN sit either side of the hub status, as one group in the middle,
   well clear of E-STOP. */
#gc-bottom .gc-mid{flex:1;display:flex;align-items:center;justify-content:center;gap:14px;min-width:0;}
#gc-bottom .gc-mid .ctrl-btn{flex:0 0 auto;padding:10px 22px;}
#gc-bottom .gc-stat{text-align:center;white-space:nowrap;}
/* Held upright this landscape screen is too narrow for either row as it
   stands.  The dials and CLEAR/SET tighten up to fit one line, and the bottom
   bar gives the MOVE/status/RUN group a line of its own, above the one E-STOP
   is on. */
@media (orientation:portrait){
  #gc-ctrl-row{gap:12px;}
  #gc-ctrl-row .ctrl-btn{padding:12px 18px;}
  #gc-bottom{flex-wrap:wrap;row-gap:6px;}
  #gc-bottom .gc-mid{order:-1;flex:1 0 100%;}
}
#gc-estop{background:var(--red);border-color:var(--red);color:#fff;flex:0 0 auto;padding:10px 22px;}
#gc-estop:active{background:var(--red-lit);}
#gc-exit{background:var(--blue);border-color:var(--blue-lit);color:#fff;flex:0 0 auto;}

/* ============================================================
   Extended view  (tablet / large screen)
   ============================================================ */
#ext-view{flex-direction:column;}
.ext-header{display:flex;align-items:center;gap:8px;padding:8px 12px;
  background:var(--surf);border-bottom:1px solid var(--border);flex-shrink:0;}
.view-toggle-btn{padding:5px 10px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:11px;cursor:pointer;
  flex-shrink:0;white-space:nowrap;}
.ext-nav{display:flex;gap:4px;flex:1;justify-content:center;}
.ext-tab{padding:7px 20px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:13px;cursor:pointer;font-weight:500;}
.ext-tab.active{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.ext-tab.armed{background:var(--orange);border-color:var(--orange);color:#fff;}
.ext-hdr-btn{padding:7px 20px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:13px;cursor:pointer;font-weight:500;}
.ext-hdr-btn.armed{background:var(--orange);border-color:var(--orange);color:#fff;}
.ext-estop-btn{padding:7px 14px;border-radius:6px;border:none;
  background:var(--red);color:#fff;font-size:13px;font-weight:600;cursor:pointer;flex-shrink:0;}
/* A phone held upright: the tabs on a line of their own, and nothing off the edge. */
@media (max-width:639px){
  .ext-header{flex-wrap:wrap;}
  .ext-nav{order:1;flex:1 0 100%;}
  .ext-hdr-r{flex:1;min-width:0;justify-content:flex-end;}
  .ext-hdr-r .ext-hdr-btn{padding:7px 12px;}
  .ext-hdr-r #ext-place{flex-shrink:1;min-width:0;}
}
.ext-body{flex:1;overflow:hidden;position:relative;}
.ext-page{display:none;width:100%;height:100%;overflow-y:auto;padding:10px;
  flex-direction:column;gap:10px;}
.ext-page.show{display:flex;}

.ext-dial-wrap{display:flex;flex-direction:column;align-items:center;gap:3px;}

/* --- Positions page --- */
/* The rows share the grid-area height (flex:1 each) so all five always fit,
   shrinking on short windows instead of overflowing and hiding the last one. */
.ext-pos-table{display:flex;flex-direction:column;gap:6px;flex:1;min-height:0;height:100%;}
.ext-pos-row{display:flex;gap:4px;align-items:stretch;flex:1 1 0;min-height:0;max-height:34%;}
.ext-pos-cam-lbl{width:64px;flex-shrink:0;font-size:11px;font-weight:700;
  text-align:right;padding-right:8px;align-self:center;line-height:1.2;
  overflow:hidden;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;
  -webkit-box-orient:vertical;}
.ext-pos-cells{display:flex;gap:4px;flex:1;min-height:0;}
/* No fixed aspect-ratio: cells fill the (flexing) row height, so the grid
   scales with the window rather than being locked to a width-derived square. */
.ext-pcell{flex:1;min-height:0;border-radius:5px;background:var(--surf2);
  border:2px solid var(--border);font-size:24px;color:var(--dim);
  display:flex;align-items:center;justify-content:center;cursor:pointer;
  text-align:center;padding:4px;line-height:1.1;word-break:break-all;overflow:hidden;}
.ext-pcell.at-pos,.ext-pcell.moving,.ext-pcell.la-moving,.ext-pcell.la-done{
  border-width:4px;padding:2px;}
/* A named cell: the 24 px number size broke "Podium" into "Podiu / m", so a
   name gets a size that fits a word to the cell, and wraps between words. */
.ext-pcell.named{font-size:clamp(11px,1.25vw,16px);word-break:normal;overflow-wrap:anywhere;}
.ext-pcell.stored{border-color:var(--stored);color:var(--text);}
.ext-pcell.at-pos{background:rgba(102,187,106,.15);border-color:var(--green-lit);color:var(--text);}
.ext-pcell.moving{border-color:var(--yellow);color:var(--text);}
.ext-pcell.moving.flash-off{border-color:var(--surf2);}
.ext-pcell.la-arrow{font-size:26px;color:var(--text);}
/* Per-row speed dials on positions page */
.ext-pos-dials{display:flex;gap:6px;padding-left:8px;flex-shrink:0;align-items:center;align-self:center;}
.ext-pos-dial-wrap{display:flex;flex-direction:column;align-items:center;gap:1px;}
.ext-pos-dial-cv{width:40px;height:40px;display:block;}
.ext-pos-dial-lbl{font-size:9px;color:var(--dim);text-transform:uppercase;letter-spacing:.04em;}
/* Positions page — grid top, control strip bottom */
#ext-page-positions{flex-direction:column;padding:0;gap:0;overflow:hidden;}
.ext-pos-grid-area{flex:1;min-height:0;overflow:hidden;padding:6px 8px;}   /* room for a row's border */
/* Bottom control strip is a static share of the page height; the joystick
   inside resizes to it (sizeExtPosControls, re-run on window resize). */
.ext-pos-ctrl-strip{flex-shrink:0;height:38%;border-top:1px solid var(--border);
  display:flex;flex-direction:row;align-items:stretch;}
/* Slider column */
.ext-pos-sliders{flex-shrink:0;display:flex;flex-direction:column;
  justify-content:space-evenly;gap:0;padding:8px 8px;border-right:1px solid var(--border);}
.ext-pos-sl-grp{display:flex;flex-direction:column;align-items:center;gap:3px;}
.ext-pos-sl-title{font-size:9px;color:var(--dim);text-transform:uppercase;letter-spacing:.04em;}
/* Middle: cam bar + set/clear + dials */
.ext-pos-middle{flex:1;display:flex;flex-direction:column;justify-content:center;
  gap:6px;padding:8px 12px;border-right:1px solid var(--border);}
.ext-pos-ctrls{flex:1;display:flex;flex-direction:row;align-items:center;
  justify-content:center;gap:16px;flex-wrap:wrap;}
.ext-pos-act-btn{padding:11px 22px;border-radius:8px;background:var(--surf2);
  border:1px solid var(--border);color:var(--text);font-size:14px;font-weight:600;cursor:pointer;text-align:center;}
.ext-pos-act-btn.armed{background:var(--orange);border-color:var(--orange);color:#fff;}
.ext-pos-act-btn.clear-armed{background:var(--red-lit);border-color:var(--red-lit);color:#fff;}
/* Held upright a tablet leaves the middle too narrow for that one row, and it
   wrapped: Slider dial, CLEAR, RUN / SET, Pan/Tilt dial.  Three lines instead
   — CLEAR and SET, RUN centred under them, then the two dials side by side,
   each under the button on its side.  Four equal columns make the three
   buttons one width, and the lines are well apart: a finger meant for one
   must not catch the next. */
@media (orientation:portrait){
  .ext-pos-ctrls{display:grid;align-self:center;align-content:center;gap:40px 16px;
    grid-template-columns:repeat(4,1fr);
    grid-template-areas:"clr clr set set" ". run run ." "sz sz pt pt";}
  #ext-pos-clear-btn{grid-area:clr;}
  #ext-pos-run-btn{grid-area:run;}
  #ext-pos-set-btn{grid-area:set;}
  #ext-pos-dial-sz-wrap{grid-area:sz;}
  #ext-pos-dial-pt-wrap{grid-area:pt;}
}
/* Joystick section */
.ext-pos-joy-wrap{display:flex;flex-direction:column;align-items:center;
  justify-content:center;padding:6px 8px;flex-shrink:0;}
/* GC on: a game controller does the moving (an iPad in a GameSir G8+, say), so
   the faders and the stick go, and the strip shrinks to what is left.  The
   speed dials go to its ends, in a little from the edges; the cameras sit above
   CLEAR / RUN / SET between them, along the bottom, with a clear gap between
   the two rows; the positions take the rest of the height.  First tried with
   the dials at the very edges, a 10 px gap and the positions taking all the
   height: "stretched a bit too far" (2026-10-14), so the gap now gives some of
   it back.  Seven columns put three buttons in the middle of one row under the
   cameras: spacer, CLEAR, RUN, SET, spacer.
   --gc-edge is the space under CLEAR / RUN / SET, lifted well clear of the
   bottom edge and the home indicator (they sit right where it is), and the same
   space again above the camera buttons, down from the positions: the operator
   asked for the two to match.  The strip's top padding is that less the 7 px
   already between them, its 1 px border and the camera bar's 6 px padding, and
   less the positions' own 6 px. */
#btn-ext-gc.on{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
#ext-view.gc{--gc-edge:max(32px,calc(env(safe-area-inset-bottom) + 16px));}
#ext-view.gc .ext-pos-sliders,
#ext-view.gc .ext-pos-joy-wrap{display:none;}
#ext-view.gc .ext-pos-ctrl-strip{height:auto;
  padding:calc(var(--gc-edge) - 13px) clamp(32px,6vw,96px) var(--gc-edge);}
#ext-view.gc .ext-pos-middle{display:grid;flex:1;min-width:0;padding:0;border-right:none;
  grid-template-columns:auto 1fr auto auto auto 1fr auto;
  align-items:center;gap:clamp(32px,7vh,56px) 16px;}
#ext-view.gc .ext-pos-ctrls{display:contents;}
#ext-view.gc #ext-pos-cam-bar{grid-column:2/7;grid-row:1;min-width:0;}
#ext-view.gc #ext-pos-dial-sz-wrap{grid-column:1;grid-row:1/3;}
#ext-view.gc #ext-pos-clear-btn{grid-column:3;grid-row:2;}
#ext-view.gc #ext-pos-run-btn{grid-column:4;grid-row:2;}
#ext-view.gc #ext-pos-set-btn{grid-column:5;grid-row:2;}
#ext-view.gc #ext-pos-dial-pt-wrap{grid-column:7;grid-row:1/3;}
.ext-pcell.ext-pos-sel{border-color:var(--green-lit);box-shadow:0 0 0 2px var(--green-lit);color:var(--text);}

/* --- Config page --- */
.ext-config-cams{display:flex;flex-direction:row;gap:10px;overflow-x:auto;justify-content:space-evenly;}
.ext-config-cam{flex:1;min-width:160px;max-width:220px;background:var(--surf);border-radius:10px;
  border:1px solid var(--border);border-left-width:3px;padding:10px 10px 14px;
  display:flex;flex-direction:column;gap:0;overflow-y:auto;}
.ext-cfg-name{font-size:14px;font-weight:700;display:flex;align-items:center;gap:7px;
  margin-bottom:8px;}
.ext-cfg-dot{width:8px;height:8px;border-radius:50%;background:var(--dim);flex-shrink:0;}
.ext-cfg-dot.on{background:var(--green-lit);}
/* Action buttons */
.ext-cfg-actions{display:flex;flex-direction:column;gap:5px;margin-bottom:12px;}
.ext-cfg-act{width:100%;padding:7px 4px;border-radius:6px;border:1px solid var(--border);
  background:var(--surf2);color:var(--text);font-size:11px;font-weight:600;cursor:pointer;
  text-align:center;white-space:nowrap;}
.ext-cfg-act:disabled{opacity:.35;cursor:default;}
.ext-cfg-act.home{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.ext-cfg-act.home:disabled{background:var(--surf2);border-color:var(--border);color:var(--dim);}
.ext-cfg-act.refbtn{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.ext-cfg-limits{margin-top:12px;}
.ext-cfg-limrow{display:flex;flex-direction:row;gap:6px;}
.ext-cfg-act.limbtn{flex:1;width:auto;background:var(--orange);border-color:var(--orange);color:#fff;}
.ext-cfg-act.limbtn:disabled{background:var(--surf2);border-color:var(--border);color:var(--dim);}
.ext-cfg-act.refbtn:disabled{background:var(--surf2);border-color:var(--border);color:var(--dim);}
/* Speed preset tables */
.ext-spd-section{margin-bottom:10px;}
.ext-spd-hdr{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.05em;
  margin-bottom:4px;padding-bottom:2px;border-bottom:1px solid var(--border);}
.ext-spd-row{display:flex;align-items:center;gap:3px;margin-bottom:3px;}
.ext-spd-lbl{font-size:10px;color:var(--dim);width:12px;flex-shrink:0;text-align:right;}
.ext-spd-inp{width:48px;background:var(--surf2);border:1px solid var(--border);border-radius:4px;
  color:var(--text);font-size:11px;padding:2px 3px;text-align:right;min-width:0;}
.ext-spd-inp:disabled{opacity:.35;}
.ext-spd-inp:focus{outline:1px solid var(--blue-lit);border-color:var(--blue-lit);}
.ext-spd-unit{font-size:9px;color:var(--dim);white-space:nowrap;}
/* Orientation flags — one per line */
.ext-ori-section{margin-top:2px;}
.ext-ori-hdr{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.05em;
  margin-bottom:4px;padding-bottom:2px;border-bottom:1px solid var(--border);}
.ext-ori-flag-row{display:flex;align-items:center;justify-content:space-between;
  padding:3px 0;border-bottom:1px solid rgba(255,255,255,.04);}
.ext-ori-flag-lbl{font-size:11px;color:var(--text);}
.ext-ori-btn{position:relative;flex-shrink:0;width:44px;height:26px;border-radius:13px;
  border:none;background:#555;padding:0;cursor:pointer;
  transition:background .2s;}
.ext-ori-btn::after{content:'';position:absolute;top:3px;left:3px;width:20px;height:20px;
  border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.4);
  transition:transform .2s;}
.ext-ori-btn.on{background:var(--blue);}
.ext-ori-btn.on::after{transform:translateX(18px);}
.ext-ori-btn:disabled{opacity:.35;cursor:default;}

/* ============================================================
   Focus buttons  (optional — Camera → "Focus buttons")
   ============================================================ */
/* The PC app's crosshair: a ring with four ticks, red when the camera can take
   the command, grey when it cannot, green for a moment after a tap to show the
   command was SENT.  The Blackmagic protocol has no acknowledgement, so that
   flash claims nothing more. */
.focus-btn{display:none;flex-shrink:0;padding:0;border:none;background:none;cursor:pointer;
  color:#F44336;border-radius:50%;}
.focus-btn.show{display:block;}
.focus-btn svg{display:block;width:100%;height:100%;}
.focus-btn .fb-fill{fill:currentColor;fill-opacity:0;}
.focus-btn:active:not(:disabled) .fb-fill,.focus-btn.sent .fb-fill{fill-opacity:.27;}
.focus-btn.sent{color:#4CAF50;}
.focus-btn:disabled{color:#555;cursor:default;}
/* Level with the dials' faces, not their captions: 15 px is the caption and
   its gap under each dial. */
#p-focus{width:52px;height:52px;margin-bottom:15px;}
#l-focus{width:44px;height:44px;}    /* between the speed arcs; see sizeJoysticks */
.gc-pos-grid.with-focus{grid-template-columns:repeat(10,minmax(0,84px)) minmax(0,64px);}
.gc-pos-grid .focus-btn{width:100%;max-width:64px;aspect-ratio:1;align-self:center;justify-self:center;}
.ext-pos-row .focus-btn{height:64%;max-height:56px;min-height:26px;aspect-ratio:1;
  align-self:center;margin-left:4px;}
/* Drawn at half size inside the same box: the row keeps its spacing and the
   finger keeps the whole box to aim at. */
.ext-pos-row .focus-btn svg{transform:scale(.5);}

/* ============================================================
   Move  (the GC screen's missing jog controls, in a closable popup)
   ============================================================ */
#move-sheet{position:fixed;inset:0;z-index:45;display:none;align-items:center;
  justify-content:center;background:rgba(0,0,0,.6);
  padding:max(8px,env(safe-area-inset-top)) max(8px,env(safe-area-inset-right))
          max(8px,env(safe-area-inset-bottom)) max(8px,env(safe-area-inset-left));}
#move-sheet.show{display:flex;}
.move-card{width:min(100%,920px);height:min(100%,560px);display:flex;flex-direction:column;
  background:var(--cam-bg);border:1px solid var(--border);border-radius:14px;overflow:hidden;}
.move-head{display:flex;align-items:center;gap:8px;padding:6px 8px 6px 14px;flex-shrink:0;
  background:var(--surf);border-bottom:1px solid var(--border);}
.move-title{flex:1;font-size:15px;font-weight:600;color:var(--cam-color);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.move-close{width:44px;height:44px;border-radius:10px;border:1px solid var(--border);
  background:var(--surf2);color:var(--text);font-size:20px;cursor:pointer;flex-shrink:0;}
.move-close:active{background:var(--blue);}
.move-body{flex:1;min-height:0;display:flex;align-items:center;justify-content:space-around;
  gap:12px;padding:10px 14px;}
.move-faders{flex:1;min-width:0;display:flex;flex-direction:column;justify-content:center;
  align-items:center;gap:14px;}
.move-joy{flex:1;min-width:0;display:flex;flex-direction:column;align-items:center;position:relative;}
/* Taller than wide (a phone held upright): the faders above the stick, as on
   the portrait screen.  Set by sizeMoveControls, which sizes them to match. */
.move-body.tall{flex-direction:column;justify-content:center;}
.move-body.tall .move-faders,.move-body.tall .move-joy{flex:0 0 auto;width:100%;}
#mv-focus{width:56px;height:56px;position:absolute;}  /* placed by sizeMoveControls */
/* Upright, the card can be taller: the stick gets what the faders and the
   focus button leave. */
@media (orientation:portrait){ .move-card{height:min(100%,680px);} }

/* ============================================================
   Camera control  (a sheet over the phone views; a page in Extended)
   ============================================================ */
#cam-sheet{position:fixed;inset:0;z-index:40;background:var(--bg);display:none;
  flex-direction:column;padding:env(safe-area-inset-top) env(safe-area-inset-right) 0
  env(safe-area-inset-left);}
#cam-sheet.show{display:flex;}
.cam-sheet-bar{display:flex;align-items:center;gap:8px;padding:8px 12px;flex-shrink:0;
  background:var(--surf);border-bottom:1px solid var(--border);}
.cam-sheet-title{flex:1;font-size:15px;font-weight:600;}
.cam-sheet-done{padding:9px 20px;border-radius:8px;border:1px solid var(--blue-lit);
  background:var(--blue);color:#fff;font-size:14px;font-weight:600;cursor:pointer;}
/* Scrolls, in a page whose body refuses touch scrolling (touch-action:none, so
   a drag on a joystick never moves the page) — pan-y here gives it back to
   this box and nothing else. */
.cam-sheet-body{flex:1;min-height:0;overflow-y:auto;touch-action:pan-y;
  padding:10px 10px max(18px,env(safe-area-inset-bottom));}
#ext-page-camera{touch-action:pan-y;}
#cam-panel{width:100%;max-width:1400px;margin:0 auto;display:flex;flex-direction:column;gap:10px;}
.camc-mode{display:flex;flex-direction:column;gap:10px;}
.camc-mode[hidden]{display:none;}
.camc-note{font-size:11.5px;color:var(--dim);line-height:1.55;max-width:760px;}
.camc-note b{color:var(--text);font-weight:600;}

/* ---- everyday: one row per camera ---- */
.camc-rows{display:flex;flex-direction:column;gap:8px;}
.camc-row{display:grid;grid-template-columns:1fr auto auto;
  grid-template-areas:"id af rec" "steps steps steps";gap:8px 8px;align-items:center;
  padding:10px;background:var(--surf);border:1px solid var(--border);
  border-left:4px solid var(--acc);border-radius:10px;}
.camc-id{grid-area:id;display:flex;flex-direction:column;gap:2px;min-width:0;}
.camc-name{font-size:14px;font-weight:700;color:var(--acc);}
.camc-state{font-size:12px;color:var(--dim);}
.camc-state.ok{color:var(--green-lit);}
.camc-state.bad{color:var(--red-lit);}
.camc-steps{grid-area:steps;display:flex;gap:8px;}
.camc-af{grid-area:af;}
.camc-rec{grid-area:rec;width:92px;}   /* Record / Stop, without the row reflowing */
@media (min-width:760px){
  .camc-row{grid-template-columns:minmax(150px,1fr) auto minmax(330px,auto) auto;
    grid-template-areas:"id af steps rec";padding:10px 14px;}
}
.camc-btn{height:44px;padding:0 14px;border-radius:8px;border:1px solid var(--border);
  background:var(--surf2);color:var(--text);font-size:14px;font-weight:600;cursor:pointer;
  white-space:nowrap;}
.camc-btn:active:not(:disabled){background:var(--blue);border-color:var(--blue-lit);}
.camc-btn.blue{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.camc-btn.fired,.camc-btn.blue.fired{background:#43a047;border-color:#66bb6a;color:#fff;}
/* Red only while the CAMERA says it is recording — never because Record was
   pressed: a tally that lies is worse than none. */
.camc-btn.rolling{background:#c62828;border-color:#ef5350;color:#fff;}
.camc-btn:disabled,.camc-btn.blue:disabled,.camc-btn.rolling:disabled{
  background:#202020;color:#5a5a5a;border-color:#2a2a2a;cursor:default;}
/* A stepper: − / the camera's number / +.  The number is what the CAMERA last
   reported and never what was sent, so it reads "—" until the camera speaks. */
.camc-step{flex:1;display:flex;align-items:stretch;height:44px;min-width:0;
  border:1px solid var(--border);border-radius:8px;overflow:hidden;background:var(--surf2);}
.camc-sb{width:44px;flex-shrink:0;border:none;background:var(--surf2);color:var(--text);
  font-size:22px;font-weight:600;cursor:pointer;}
.camc-sb:active:not(:disabled){background:var(--blue);}
.camc-sb:disabled{color:#4a4a4a;cursor:default;}
.camc-sv{flex:1;min-width:58px;display:flex;flex-direction:column;align-items:center;
  justify-content:center;background:var(--bg);border-left:1px solid var(--border);
  border-right:1px solid var(--border);line-height:1.15;}
.camc-sv small{font-size:9px;color:var(--dim);letter-spacing:.09em;text-transform:uppercase;}
.camc-sv b{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums;}
@media (min-width:760px){ .camc-step{flex:0 0 auto;width:164px;} }
.camc-opt{display:flex;align-items:center;gap:12px;padding:12px;background:var(--surf);
  border:1px solid var(--border);border-radius:10px;}
.camc-opt-txt{flex:1;font-size:13px;line-height:1.4;}
.camc-opt-txt small{display:block;font-size:11px;color:var(--dim);}
.camc-foot{display:flex;justify-content:flex-end;}

/* ---- advanced: the full surface for one camera ---- */
.camc-adv-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap;}
.camc-pick{display:flex;gap:6px;flex:1;min-width:260px;}
.camc-pick button{flex:1;min-width:0;height:48px;border-radius:12px;border:3px solid #333;
  font-size:15px;font-weight:700;cursor:pointer;padding:0 6px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.camc-link{font-size:12.5px;text-align:center;color:#e0a030;}
.camc-link.ok{color:#7dc47d;}
.camc-adv-body{display:grid;grid-template-columns:1fr;gap:10px;align-items:start;}
@media (min-width:1000px){
  .camc-adv-body{grid-template-columns:minmax(330px,380px) 1fr;}
}
.camc-card{background:var(--surf);border:1px solid var(--border);border-radius:10px;
  padding:14px;display:flex;flex-direction:column;gap:14px;min-width:0;}
.camc-card h3{font-size:14px;font-weight:600;color:var(--text);}
.camc-card h3.gap{margin-top:8px;}
.camc-field{display:flex;align-items:center;gap:10px;min-height:44px;}
.camc-field > label{width:62px;flex-shrink:0;font-size:13px;color:#9aa0a8;}
.camc-field .camc-step{flex:1;width:auto;}
.camc-sel,.camc-num{flex:1;min-width:0;height:44px;border:none;background:var(--bg);
  color:#e6e8ec;font-size:16px;font-weight:600;text-align:center;text-align-last:center;
  font-variant-numeric:tabular-nums;-webkit-appearance:none;appearance:none;border-radius:0;}
.camc-num::-webkit-inner-spin-button,.camc-num::-webkit-outer-spin-button{-webkit-appearance:none;margin:0;}
.camc-num{-moz-appearance:textfield;user-select:text;-webkit-user-select:text;}
.camc-sel.solo{border:1px solid var(--border);border-radius:8px;background:var(--surf2);}
.camc-unit{display:flex;align-items:center;padding-right:10px;background:var(--bg);
  color:var(--dim);font-size:13px;}
.camc-pair{display:flex;gap:8px;}
.camc-pair .camc-btn{flex:1;}
.camc-out{width:64px;flex-shrink:0;text-align:right;font-size:14px;font-weight:600;
  color:#e6e8ec;font-variant-numeric:tabular-nums;}
/* Sliders big enough for a fingertip: a 28 px handle on a 10 px groove, the
   same as the PC panel.  --fill paints the travel so far, set from JS. */
.camc-range{-webkit-appearance:none;appearance:none;flex:1;min-width:0;height:44px;
  background:transparent;margin:0;--fill:50%;}
.camc-range::-webkit-slider-runnable-track{height:10px;border-radius:5px;
  background:linear-gradient(var(--blue),var(--blue)) 0 0/var(--fill) 100% no-repeat,#3a3f45;}
.camc-range::-webkit-slider-thumb{-webkit-appearance:none;width:28px;height:28px;
  margin-top:-9px;border-radius:50%;background:#e6e8ec;border:1px solid #10131a;}
.camc-range:active::-webkit-slider-thumb{background:#bbdefb;}
.camc-range::-moz-range-track{height:10px;border-radius:5px;background:#3a3f45;}
.camc-range::-moz-range-progress{height:10px;border-radius:5px;background:var(--blue);}
.camc-range::-moz-range-thumb{width:28px;height:28px;border-radius:50%;background:#e6e8ec;
  border:1px solid #10131a;}
.camc-cc-head{display:flex;align-items:center;gap:10px;}
.camc-cc-head h3{flex:1;}
.camc-wsel{display:none;gap:4px;}
.camc-wsel button{flex:1;height:40px;border-radius:8px;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:14px;font-weight:600;cursor:pointer;}
.camc-wsel button.on{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
.camc-cc-cols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:22px;}
.camc-cc-col{display:flex;flex-direction:column;gap:18px;min-width:0;}
.camc-wheel{display:flex;flex-direction:column;gap:2px;min-width:0;}
.camc-wt{display:flex;align-items:center;justify-content:center;gap:6px;
  font-size:13px;font-weight:600;color:#cfd3d8;}
.camc-wreset{width:30px;height:30px;border-radius:50%;border:1px solid var(--border);
  background:var(--surf2);color:var(--dim);font-size:15px;cursor:pointer;padding:0;}
.camc-wreset:active{background:var(--blue);color:#fff;}
.camc-wheel canvas{display:block;width:100%;touch-action:none;}
.camc-sl{display:flex;flex-direction:column;gap:2px;min-width:0;}
/* flex:1 is for a slider in a row; stacked under its label it would take the
   column's flex basis of 0 and collapse to the height of the groove. */
.camc-sl .camc-range{flex:none;width:100%;}
.camc-sl-head{display:flex;justify-content:space-between;align-items:baseline;}
.camc-sl-head span{font-size:11px;color:#9aa0a8;}
.camc-sl-head b{font-size:12px;font-weight:600;color:#e6e8ec;font-variant-numeric:tabular-nums;}
/* A phone is too narrow for three wheels: one at a time, picked above it, and
   the six sliders underneath in pairs.  The columns dissolve (display:contents)
   so the same markup lays out both ways. */
@media (max-width:639px){
  .camc-wsel{display:flex;}
  .camc-cc-cols{grid-template-columns:1fr 1fr;gap:14px 12px;}
  .camc-cc-col{display:contents;}
  .camc-wheel{grid-column:1/-1;display:none;}
  .camc-wheel.on{display:flex;}
  .camc-wheel canvas{max-width:340px;margin:0 auto;}
  .camc-sl{order:1;}
}
</style>
</head>
<body>

<!-- ======================================================= PORTRAIT -->
<div id="portrait-view" class="view">
  <div class="cam-bar" id="p-cam-bar"></div>
  <div class="pos-grid" id="p-pos-grid"></div>
  <!-- CLEAR / SET right under the positions they act on. -->
  <div class="ctrl-bar">
    <button class="ctrl-btn" id="btn-clear-p">CLEAR</button>
    <button class="ctrl-btn run-btn" id="btn-run-p">RUN</button>
    <button class="ctrl-btn" id="btn-set">SET</button>
  </div>
  <div id="p-ctrl-area">
    <div class="hsl-group">
      <span class="joy-title">&#8592; ZOOM &#8594;</span>
      <canvas class="hsl-c" id="p-hsl-zoom"></canvas>
    </div>
    <div class="hsl-group">
      <span class="joy-title">&#8592; SLIDER &#8594;</span>
      <canvas class="hsl-c" id="p-hsl-slider"></canvas>
    </div>
    <canvas class="jc" id="p-joy"></canvas>
    <!-- EDIT and E-STOP in the joystick's bottom corners, where the PAN / TILT
         captions were; sizePortraitControls keeps the stick clear of them. -->
    <div class="p-joy-btns" id="p-joy-btns">
      <button class="ctrl-btn" id="btn-edit">EDIT</button>
      <button class="ctrl-btn" id="btn-estop-p">E-STOP</button>
    </div>
  </div>
  <div class="dial-bar">
    <div class="dial-wrap" id="p-dial-sz-wrap">
      <canvas id="dial-sz" width="72" height="72"></canvas>
      <span class="dial-lbl">Slider</span>
    </div>
    <button class="focus-btn" id="p-focus" data-cam="sel"></button>
    <div class="dial-wrap" id="p-dial-pt-wrap">
      <canvas id="dial-pt" width="72" height="72"></canvas>
      <span class="dial-lbl">Pan / Tilt</span>
    </div>
  </div>
  <div class="stat-bar" style="display:flex;align-items:center;justify-content:space-between;">
    <div class="place"><span class="ws-dot" id="p-dot"></span><span id="p-stat">Connecting…</span></div>
    <div style="display:flex;gap:6px;">
      <button class="view-toggle-btn" id="btn-cam-p">&#9678; Camera</button>
      <button class="view-toggle-btn" id="btn-to-ext-p">&#8862; Extended</button>
    </div>
  </div>
</div>

<!-- ======================================================= LANDSCAPE -->
<div id="landscape-view" class="view">
  <div id="l-top">
    <div class="cam-bar" id="l-cam-bar"></div>
    <button id="btn-fs" title="Fullscreen">
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor"
           stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M2 6V2h4M10 2h4v4M2 10v4h4M14 10v4h-4"/>
      </svg>
    </button>
    <button class="ctrl-btn" id="btn-estop-l">E-STOP</button>
  </div>
  <div id="joy-area">
    <div id="arc-row">
      <div class="arc-cell"><canvas id="sz-arc" class="arc-c"></canvas></div>
      <button class="focus-btn" id="l-focus" data-cam="sel"></button>
      <div class="arc-cell"><canvas id="pt-arc" class="arc-c"></canvas></div>
    </div>
    <div id="controls-row">
      <div class="joy-panel" id="joy-left-panel">
        <div class="hsl-group">
          <span class="joy-title">&#8592; ZOOM &#8594;</span>
          <canvas class="hsl-c" id="hsl-zoom"></canvas>
        </div>
        <div class="hsl-group">
          <span class="joy-title">&#8592; SLIDER &#8594;</span>
          <canvas class="hsl-c" id="hsl-slider"></canvas>
        </div>
      </div>
      <div class="joy-panel" id="joy-right-panel">
        <canvas class="jc" id="joy-right"></canvas>
      </div>
    </div>
  </div>
  <div class="stat-bar" style="display:flex;align-items:center;justify-content:space-between;">
    <button class="view-toggle-btn" id="btn-to-gc-l">&#127918; GC</button>
    <div class="place"><span class="ws-dot" id="l-dot"></span><span id="l-stat">Connecting…</span></div>
    <div style="display:flex;gap:6px;">
      <button class="view-toggle-btn" id="btn-cam-l">&#9678; Camera</button>
      <button class="view-toggle-btn" id="btn-to-ext-l">&#8862; Extended</button>
    </div>
  </div>
</div>

<!-- =================================================== GAME-CONTROLLER -->
<!-- Stripped-down landscape screen for when a Bluetooth pad handles motion:
     pick the camera, recall/set/clear positions, run them and set speeds; no
     on-screen jog controls, unless MOVE opens them in a popup. -->
<div id="gc-view" class="view">
  <div class="cam-bar" id="gc-cam-bar"></div>
  <div class="pos-grid gc-pos-grid" id="gc-pos-grid"></div>
  <div id="gc-ctrl-row">
    <div class="dial-wrap" id="gc-dial-sz-wrap">
      <canvas id="gc-dial-sz"></canvas>
      <span class="dial-lbl">Slider</span>
    </div>
    <button class="ctrl-btn" id="gc-clear">CLEAR</button>
    <button class="ctrl-btn" id="gc-set">SET</button>
    <div class="dial-wrap" id="gc-dial-pt-wrap">
      <canvas id="gc-dial-pt"></canvas>
      <span class="dial-lbl">Pan / Tilt</span>
    </div>
  </div>
  <div id="gc-bottom">
    <div style="display:flex;gap:6px;">
      <button class="view-toggle-btn" id="gc-exit">&#127918; GC</button>
      <button class="view-toggle-btn" id="gc-cam">&#9678; Camera</button>
    </div>
    <div class="gc-mid">
      <!-- The on-screen jog controls this screen leaves out, when wanted -->
      <button class="ctrl-btn" id="gc-move">MOVE</button>
      <div class="gc-stat place"><span class="ws-dot" id="gc-dot"></span><span id="gc-stat">Connecting…</span></div>
      <button class="ctrl-btn run-btn" id="gc-run">RUN</button>
    </div>
    <button class="ctrl-btn" id="gc-estop">E-STOP</button>
  </div>
</div>

<!-- ====================================================== CALIB OVERLAY -->
<div id="calib-sheet">
  <div id="calib-card">
    <div id="calib-title"></div>
    <div id="calib-detail"></div>
    <div class="calib-btns">
      <button class="calib-btn" id="calib-cancel-btn">Cancel</button>
    </div>
  </div>
</div>

<div id="pair-sheet">
  <div id="pair-card">
    <div id="pair-title">Pairing conflict</div>
    <div id="pair-detail"></div>
    <div class="pair-btns">
      <button class="pair-btn pair-replace" id="pair-replace-btn">Replace</button>
      <button class="pair-btn" id="pair-ignore-btn">Ignore</button>
    </div>
  </div>
</div>

<!-- What a mount is asked for each time it has been switched on, the most used first. -->
<div id="home-pop">
  <div id="home-name"></div>
  <button class="home-btn" id="home-zm">Home Zoom</button>
  <button class="home-btn" id="home-sl">Home Slider</button>
  <button class="home-btn" id="home-ref">Ref 0/0</button>
</div>

<!-- Where this device is: asked when there are several locations and it has not been
     told, and by a tap on the name of the one it shows. -->
<div id="place-sheet">
  <div id="place-card">
    <h2>Where are you?</h2>
    <p class="mnt-note" style="margin-bottom:6px;">This device shows the cameras of one
      location. It remembers which.</p>
    <div id="place-list"></div>
  </div>
</div>

<!-- ============================================================ MOVE -->
<!-- The on-screen jog controls the GC screen leaves out — zoom, slider and the
     pan/tilt stick — for when the pad is not to hand.  Closable: tap ✕ or
     outside it. -->
<div id="move-sheet">
  <div class="move-card" id="move-card">
    <div class="move-head">
      <span class="move-title" id="move-title">Move</span>
      <button class="move-close" id="move-close" aria-label="Close">&#10005;</button>
    </div>
    <div class="move-body" id="move-body">
      <div class="move-faders">
        <div class="hsl-group">
          <span class="joy-title">&#8592; ZOOM &#8594;</span>
          <canvas class="hsl-c" id="mv-hsl-zoom"></canvas>
        </div>
        <div class="hsl-group">
          <span class="joy-title">&#8592; SLIDER &#8594;</span>
          <canvas class="hsl-c" id="mv-hsl-slider"></canvas>
        </div>
      </div>
      <div class="move-joy">
        <!-- Up and to the right of the stick, where the operator put it
             (2026-10-01): placed by sizeMoveControls, out of the flow so the
             stick keeps its line with the faders.  Shown by the same switch
             as every other focus button. -->
        <button class="focus-btn" id="mv-focus" data-cam="sel"></button>
        <canvas class="jc" id="mv-joy"></canvas>
      </div>
    </div>
  </div>
</div>

<!-- ==================================================== CAMERA CONTROL -->
<!-- Blackmagic camera control over each mount's Bluetooth link — the PC app's
     Camera Control and its Advanced panel.  ONE copy of the panel, moved
     between this sheet (portrait, landscape and GC views) and the Camera page
     of the Extended view, so the two can never disagree. -->
<div id="cam-sheet">
  <div class="cam-sheet-bar">
    <span class="cam-sheet-title" id="cam-sheet-title">Camera control</span>
    <button class="cam-sheet-done" id="cam-sheet-done">Done</button>
  </div>
  <div class="cam-sheet-body" id="cam-sheet-body">
    <div id="cam-panel">

      <div class="camc-mode" id="camc-every">
        <div class="camc-rows" id="camc-rows"></div>
        <div class="camc-opt">
          <div class="camc-opt-txt">Focus buttons on the main screen
            <small>A red crosshair beside each camera's positions that fires Auto
            Focus. For Blackmagic cameras; remembered on this device.</small></div>
          <button class="ext-ori-btn" id="camc-focus-opt" aria-label="Focus buttons"></button>
        </div>
        <p class="camc-note">ISO and WB show what the <b>camera</b> reports, never
          what was last sent, so a number changes only when the camera confirms it
          &mdash; including a change made on the camera itself. Auto Focus has no
          reply: its flash means the command was sent, not that the lens moved.</p>
        <div class="camc-foot">
          <button class="camc-btn" id="camc-open-adv">Advanced&hellip;</button>
        </div>
      </div>

      <div class="camc-mode" id="camc-adv" hidden>
        <div class="camc-adv-top">
          <button class="camc-btn" id="camc-back">&lsaquo; All cameras</button>
          <div class="camc-pick" id="camc-pick"></div>
        </div>
        <div class="camc-link" id="camc-link"></div>
        <div class="camc-adv-body">
          <section class="camc-card">
            <h3>Camera</h3>
            <div class="camc-field"><label for="camc-iso">ISO</label>
              <div class="camc-step">
                <button class="camc-sb" id="camc-iso-dn" aria-label="ISO down">&minus;</button>
                <select class="camc-sel" id="camc-iso"></select>
                <button class="camc-sb" id="camc-iso-up" aria-label="ISO up">+</button>
              </div></div>
            <div class="camc-field"><label for="camc-shut">Shutter</label>
              <select class="camc-sel solo" id="camc-shut"></select></div>
            <div class="camc-field"><label for="camc-wb">Balance</label>
              <div class="camc-step">
                <button class="camc-sb" id="camc-wb-dn" aria-label="Balance down">&minus;</button>
                <input class="camc-num" id="camc-wb" type="number" inputmode="numeric"
                       min="2500" max="10000" step="50" value="5600">
                <span class="camc-unit">K</span>
                <button class="camc-sb" id="camc-wb-up" aria-label="Balance up">+</button>
              </div></div>
            <div class="camc-pair">
              <button class="camc-btn" id="camc-awb">Auto WB</button>
              <button class="camc-btn" id="camc-rwb">Restore</button>
            </div>
            <h3 class="gap">Lens</h3>
            <div class="camc-field"><label for="camc-iris">Iris</label>
              <input class="camc-range" id="camc-iris" type="range" min="0" max="100" value="50">
              <span class="camc-out" id="camc-iris-v"></span></div>
            <div class="camc-field"><label for="camc-zoom">Zoom</label>
              <input class="camc-range" id="camc-zoom" type="range" min="0" max="100" value="0">
              <span class="camc-out" id="camc-zoom-v"></span></div>
            <div class="camc-field"><label for="camc-focus">Focus</label>
              <input class="camc-range" id="camc-focus" type="range" min="0" max="100" value="50">
              <span class="camc-out" id="camc-focus-v"></span></div>
            <div class="camc-pair">
              <button class="camc-btn" id="camc-aaf">Auto Focus</button>
              <button class="camc-btn" id="camc-aai">Auto Iris</button>
            </div>
          </section>
          <section class="camc-card">
            <div class="camc-cc-head"><h3>Color Correction</h3>
              <button class="camc-btn" id="camc-reset-all">Reset All</button></div>
            <div class="camc-wsel" id="camc-wsel"></div>
            <div class="camc-cc-cols" id="camc-cc-cols"></div>
            <p class="camc-note">The grade &mdash; the wheels, Contrast, Saturation,
              Hue, Pivot and Lum Mix &mdash; takes effect only while the camera
              records <b>Blackmagic RAW</b> or <b>ProRes RAW</b>. The camera never
              reports it back, so it shows what this device last sent.</p>
          </section>
        </div>
      </div>

    </div>
  </div>
</div>

<!-- ===================================================== EXTENDED VIEW -->
<div id="ext-view" class="view">
  <!-- Header: back button | nav tabs | ws-dot + e-stop -->
  <div class="ext-header">
    <button class="view-toggle-btn" id="btn-ext-to-mobile">&#9664; Mobile</button>
    <button class="view-toggle-btn" id="btn-ext-gc">&#127918; GC</button>
    <nav class="ext-nav">
      <button class="ext-tab active" data-page="positions">Home</button>
      <button class="ext-tab" data-page="camera">Camera</button>
      <button class="ext-tab" data-page="config">Config</button>
    </nav>
    <div class="ext-hdr-r" style="display:flex;align-items:center;gap:8px;">
      <button class="view-toggle-btn" id="ext-place" hidden></button>
      <button class="ext-hdr-btn" id="btn-edit-ext">EDIT</button>
      <span class="ws-dot" id="ext-ws-dot"></span>
      <button class="ext-estop-btn" id="btn-estop-ext">E-STOP</button>
    </div>
  </div>

  <div class="ext-body">

    <!-- ---- Positions overview page ---- -->
    <div class="ext-page show" id="ext-page-positions">
      <!-- Top: full-width 5×10 grid -->
      <div class="ext-pos-grid-area">
        <div class="ext-pos-table" id="ext-pos-table"></div>
      </div>
      <!-- Bottom: control strip -->
      <div class="ext-pos-ctrl-strip">
        <!-- Slider + zoom HSliders -->
        <div class="ext-pos-sliders" id="ext-pos-sliders">
          <div class="ext-pos-sl-grp">
            <span class="ext-pos-sl-title">&#8592; ZOOM &#8594;</span>
            <canvas class="hsl-c" id="ext-pos-hsl-zoom"></canvas>
          </div>
          <div class="ext-pos-sl-grp">
            <span class="ext-pos-sl-title">&#8592; SLIDER &#8594;</span>
            <canvas class="hsl-c" id="ext-pos-hsl-slider"></canvas>
          </div>
        </div>
        <!-- Middle: cam selector + SET/CLEAR + speed dials -->
        <div class="ext-pos-middle">
          <div class="cam-bar" id="ext-pos-cam-bar" style="flex-wrap:wrap;gap:4px;margin-bottom:auto;"></div>
          <!-- Slider dial | CLEAR | RUN | SET | Pan/Tilt dial — the GC screen's
               order.  Held upright: CLEAR SET / RUN / both dials. -->
          <div class="ext-pos-ctrls">
            <div class="ext-dial-wrap" id="ext-pos-dial-sz-wrap">
              <canvas id="ext-pos-dial-sz" width="70" height="70"></canvas>
              <span class="dial-lbl">Slider</span>
            </div>
            <button id="ext-pos-clear-btn" class="ext-pos-act-btn">CLEAR</button>
            <button id="ext-pos-run-btn" class="ext-pos-act-btn run-btn">RUN</button>
            <button id="ext-pos-set-btn" class="ext-pos-act-btn">SET</button>
            <div class="ext-dial-wrap" id="ext-pos-dial-pt-wrap">
              <canvas id="ext-pos-dial-pt" width="70" height="70"></canvas>
              <span class="dial-lbl">Pan / Tilt</span>
            </div>
          </div>
        </div>
        <!-- Joystick -->
        <div class="ext-pos-joy-wrap" id="ext-pos-joy-wrap">
          <canvas class="jc" id="ext-pos-joy" style="flex-shrink:0;"></canvas>
          <div class="joy-axes" style="width:100%;max-width:200px;">
            <span>&#8592; PAN &#8594;</span><span>&#8593; TILT &#8595;</span>
          </div>
        </div>
      </div>
    </div>

    <!-- ---- Camera page: #cam-panel is moved in here when shown ---- -->
    <div class="ext-page" id="ext-page-camera"></div>

    <!-- ---- Config page ---- -->
    <div class="ext-page" id="ext-page-config">
      <div class="cfg-pages" id="cfg-pages">
        <button class="active" data-sub="cameras">Cameras</button>
        <button data-sub="mounts">Mounts</button>
      </div>
      <p class="mnt-note" id="cfg-hold">Home and Ref are also on the main screen: hold a
        camera&rsquo;s button.</p>
      <div class="ext-config-cams" id="ext-config-cams"></div>
      <div id="cfg-mounts">
        <div class="mnt-wrap">
          <h2 class="mnt-h">Paired mounts</h2>
          <p class="mnt-note">Each mount picks its camera number and hub on its own
            screen; the hub binds it on first contact. This is the hub's live
            pairing table &mdash; <b>Forget</b> frees a slot (a live mount re-pairs
            itself within ~5&nbsp;s, so use it for a retired unit). If two mounts
            claim the same number, every page asks whether to Replace or
            Ignore.</p>
          <div id="ext-mnt-list"></div>
        </div>
        <div class="mnt-wrap">
          <h2 class="mnt-h">Location</h2>
          <p class="mnt-note">The cameras shown here, and the input of the switcher each of
            them is on. From the switcher, a Blackmagic ATEM on the hub's network, every
            screen has its red border round the camera on air and its green one round the
            camera on preview. Without its address Companion can tell the hub, over OSC.</p>
          <p class="mnt-note">A foyer, say, with cameras and a switcher of its own is
            another location. Every PC, phone and display is told once at which one it is.</p>
          <div class="loc-tabs" id="loc-tabs"></div>
          <div class="loc-line" id="loc-several" hidden>
            <label><input type="checkbox" id="loc-here">This device is here</label>
            <button class="camc-btn" id="loc-remove">Remove</button>
          </div>
          <label class="loc-line"><span>Name</span>
            <input id="loc-name" type="text" maxlength="16" autocomplete="off" disabled></label>
          <label class="loc-line"><span>Switcher's IP address</span>
            <input id="loc-ip" type="text" inputmode="decimal" autocomplete="off"
                   placeholder="none" disabled></label>
          <div class="loc-cams" id="loc-cams"></div>
          <div class="loc-line">
            <span id="loc-state"></span>
            <button class="camc-btn" id="loc-test" disabled>Test</button>
          </div>
        </div>
      </div>
    </div>

  </div><!-- .ext-body -->
</div><!-- #ext-view -->

<!-- The chosen camera, on air or on preview: round a whole phone screen. -->
<div id="air-frame"></div>

<script>
// ============================================================
//  Protocol  (mirrors protocol.h)
// ============================================================
const CMD_JOG                = 0x01;
const CMD_SET_SPEED_PRESET   = 0x04;  // 10B: group(1)+preset(1)+speed_u32be(4)+accel_u32be(4)
const CMD_E_STOP             = 0x08;
const CMD_GET_STATE          = 0x0B;  // no payload: STATE_REPORT, please
const CMD_STORE_POS          = 0x0C;
const CMD_CLEAR_POS          = 0x0D;
const CMD_SET_ACTIVE_PRESET  = 0x0E;
const CMD_GOTO_SLOT          = 0x10;
const CMD_SET_ORIENTATION    = 0x07;  // 1B flags, or 3B flags+int16 tilt tenths
const CMD_FIND_LIMITS        = 0x06;  // 2B: axis(1) + stall_threshold(1)
const CMD_FIND_HOME          = 0x13;  // 2B: axis(1) + stall_threshold(1)
const CMD_SET_STALL_THRESHOLD = 0x14; // 2B: axis(1) + threshold(1) — persist StallGuard threshold
const CMD_GET_CONFIG         = 0x12;  // no payload — request orientation + speeds
const CMD_ADD_SUBJECT_START  = 0x20;  // 17B: subject_id(1) + name(16)
const CMD_ADD_SUBJECT_SET_A  = 0x21;  // no payload — record point A
const CMD_ADD_SUBJECT_SET_B  = 0x22;  // no payload — record point B + solve
const CMD_ADD_SUBJECT_ABORT  = 0x23;  // no payload — cancel calibration
const CMD_SET_REF            = 0x25;  // 1B: subject_id — set pan/tilt session reference
const SET_REF_MANUAL         = 0xFF;  // CMD_SET_REF subject_id: here is 0° / 0°
const CMD_START_LOOK_AT_MOVE = 0x27;  // 3B: subject_id, direction(0=left/1=right), speed_preset
const CMD_SWITCH_SUBJECT     = 0x28;  // 1B: subject_id
const CMD_GET_SUBJECTS       = 0x29;  // no payload: SUBJECT_LIST, please
const CMD_START_RUN          = 0x2A;  // no payload: the MOUNT cycles its stored positions
const CMD_STOP_RUN           = 0x2B;  // no payload: the mount ends its run, either kind
const CMD_START_SLIDE        = 0x2C;  // 2B: direction(1) + speed_preset(1) — ◀/▶ with no subject
const STATUS_RUN_BYTE        = 10;    // STATUS byte the mount's bridge appends: its runs
const STATUS_RUN_POSITIONS   = 0x01;  // cycling stored positions
const STATUS_RUN_LOOK_AT     = 0x02;  // ping-ponging a look-at subject
const CMD_SUBJECT_LIST       = 0x90;  // 8 records: taught(1) + name(16) + where(12)
const SUBJECT_RECORD_LEN     = 29;
const CMD_LOOK_AT_STATUS     = 0x91;  // 14B: slider_mm(4f)+pan_deg(4f)+tilt_deg(4f)+subj_id(1)+flags(1)
const CMD_STATUS             = 0x80;
const CMD_STATE_REPORT       = 0x85;  // 22B: slots(4) + presets(2) + min and max of slider and zoom
const STATE_REPORT_LIMITS_LEN = 22;
const CMD_LIMITS_FOUND       = 0x81;  // axis(1) + min(4) + max(4) + more; 0 to 0: it found none
const CMD_HOME_COMPLETE      = 0x87;  // 1B: axis; after a homing that failed as well
const CMD_NACK               = 0x83;  // 3B: refused seq(2) + reason(1)
const NACK_NO_REF            = 0x06;  // reason: no session reference — Set Ref 0/0 first
const CMD_CONFIG_REPORT      = 0x86;  // 77B: ori(1)+speeds(72)+stall(2)+tilt(2)
const CMD_REF_CONFIRMED      = 0x92;  // 8B: the reference the mount now holds
const CMD_CALIB_PROMPT       = 0x93;  // sub-state(1), and since 2026-12-23 which aim(1) + where(1)
const CALIB_PROMPT_PAYLOAD_LEN = 3;
const CALIB_AIM_THIRD        = 3;     // the subject is stored, and this one makes it better
const CALIB_AT_AN_END        = 1;     // taken at an end of the rail; 0 = in the middle
const SUBJECT_MISS_THIRD_UNFIT = 0x10;  // in SOLVED's flags, its byte [10]: the third was left out
const CMD_LA_MOVE_DIR        = 0x94;  // hub-injected: direction(1) — 0=min/◀, 1=max/▶, 0xFF=stopped
// STATUS target_slot: 8/9 mean the look-at arrows, and ONLY in look-at mode —
// on any other mount they are ordinary position slots 9 and 10.
const TARGET_SLOT_LA_MIN     = 8;
const TARGET_SLOT_LA_MAX     = 9;
const SLOT_LA_LEFT_END       = 8;   // slot_at bit: slider parked at the left end
const SLOT_LA_RIGHT_END      = 9;   // slot_at bit: slider parked at the right end
// Pairing management (hub owns the mount table; these view/set/clear it)
const CMD_GET_MOUNT_TABLE    = 0x9B;  // →hub, no payload: request a MOUNT_TABLE push
const CMD_MOUNT_TABLE        = 0x9C;  // hub→: MAC(6) per camera; all zero = unbound
const CMD_PAIR_CONFLICT      = 0x9D;  // hub→: 13B = cam(1)+new_mac(6)+old_mac(6); cam=0 = dismiss
const CMD_PAIR_DECIDE        = 0x9E;  // →hub: 8B = cam(1)+decision(1: 1=replace, 0=ignore)+new_mac(6)
const CMD_PAIR_FORGET        = 0x9F;  // →hub: 1B = cam — clear (unbind) that slot
const CMD_MOUNT_ROUTE        = 0xA0;  // hub→: 1B per camera: 0 = direct, N = via satellite N
const CMD_SAT_NAMES          = 0xA4;  // hub→: SAT_SLOTS × SAT_NAME_LEN, in slot order
const SAT_SLOTS              = 6;     // mirrors protocol.h
const SAT_NAME_LEN           = 13;    // SAT_NAME_MAX + NUL
const CMD_HEALTH             = 0x99;  // hub→: a node's health record; flags at byte 19
const CMD_CAM_CONTROL        = 0xA1;  // →mount: one Blackmagic command, relayed verbatim
const CMD_CAM_STATUS         = 0xA2;  // mount→: the camera's own report, verbatim
const HEALTH_NODE_BRIDGE     = 1;     // the mount's ESP32, which holds the camera link
const HEALTH_FLAG_BLE_BUILD  = 0x02;  // its firmware has camera support at all
const HEALTH_FLAG_BLE_LINK   = 0x04;  // ...and its camera is linked now
const HEALTH_FLAG_CAM_UNPAIRED = 0x40;  // no camera paired: the normal state, not a fault
const HUB_SENTINEL           = 0xFE;  // mount_id of a packet to or from the hub itself
const CMD_NAMES_GET          = 0xAB;  // →hub: camera numbers, 1B each
const CMD_NAME_SET           = 0xAC;  // →hub: {cam, slot | 0xFF, len, UTF-8} repeated
const CMD_NAMES              = 0xAD;  // hub→: one camera's names, its own first
const CMD_NAMES_REV          = 0xAE;  // hub→: rev(u32 BE) + named + the hub's limits
const CMD_ON_AIR             = 0xB8;  // hub→, 9B: who says so, program(4), preview(4)
const CMD_LOCATION           = 0xB9;  // →hub: ask, set, remove, test; hub→: one of them
const NAMES_SLOTS            = 10;    // position names per camera
const NAME_MAX_BYTES         = 20;    // UTF-8 bytes per name
const NAME_SLOT_CAMERA       = 0xFF;  // NAME_SET slot: the camera's own name
// CalibPrompt sub-states (mirrors protocol.h CalibPrompt enum)
const CP_MOVING_TO_A = 0x01;  // slider moving to home — wait
const CP_WAIT_SET_A  = 0x02;  // at home: aim then Set A
const CP_MOVING_TO_B = 0x03;  // slider moving to far end — wait
const CP_WAIT_SET_B  = 0x04;  // at far end: aim again then Set B; and so for the third aim
const CP_SOLVED      = 0x05;  // 3D position solved and saved
const CP_ERROR       = 0x06;  // calibration failed (bad geometry)
const STATE_JOGGING          = 1;
const STATE_MOVING_TO_POS    = 2;
const STATE_FINDING_LIMITS   = 3;
const STATE_LOOK_AT_MOVE     = 5;
const FLAG_AT_MIN_LIMIT      = 0x01;
const FLAG_AT_MAX_LIMIT      = 0x02;
const FLAG_HAS_SLIDER        = 0x10;
const FLAG_REF_SET           = 0x20;
const FLAG_LOOK_AT_ACTIVE    = 0x40;
const FLAG_LOOK_AT_MODE      = 0x80;
// Speed group identifiers (CMD_SET_SPEED_PRESET payload byte 0)
const GROUP_PAN_TILT    = 0;
const GROUP_SLIDER_ZOOM = 1;
const GROUP_ZOOM        = 2;
// Axis identifiers (CMD_FIND_HOME payload byte 0)
const AXIS_PAN    = 0;
const AXIS_TILT   = 1;
const AXIS_SLIDER = 2;
const AXIS_ZOOM   = 3;
// Orientation byte bit masks (CMD_SET_ORIENTATION / CMD_CONFIG_REPORT payload[0])
const ORI_PAN_INV    = 0x01;
const ORI_SLIDER_INV = 0x02;
const ORI_HAS_SLIDER = 0x04;
const ORI_ZOOM_INV   = 0x08;
const ORI_LANC_ZOOM  = 0x10;
const ORI_TILT_INV   = 0x20;
const ORI_LOOK_AT    = 0x40;
const NUM_MOUNTS = 20;      // the highest camera number
const NUM_ROWS   = 5;       // cameras one screen shows
// How long without a STATUS before this app calls a mount disconnected.
// Mirrors MOUNT_PRESENCE_TIMEOUT_MS in shared/protocol.h — see the note there.
// Was a bare 3000, written when a mount sent STATUS at 10 Hz.  It now sends on
// change plus a 5 s refresh, so EVERY ordinary gap exceeded that timeout: the
// mount flapped disconnected between each pair of packets and the extended
// page's speed dials, which draw blank for a disconnected mount, blinked in
// time with it.  Third place the same 10 Hz assumption was buried.
const MOUNT_PRESENCE_TIMEOUT_MS = 16000;
const NUM_SLOTS  = 10;

// ---- CRC-16/CCITT-FALSE ----
function crc16(buf, s, e) {
    let c = 0xFFFF;
    for (let i = s; i < e; i++) {
        c ^= buf[i] << 8;
        for (let b = 0; b < 8; b++)
            c = (c & 0x8000) ? ((c << 1) ^ 0x1021) & 0xFFFF : (c << 1) & 0xFFFF;
    }
    return c;
}

// ---- Packet builder ----
let _seq = 0;
function nextSeq() { return (_seq = (_seq + 1) & 0xFFFF); }

function buildPkt(mountId, cmd, payload) {
    const plen = payload ? payload.length : 0;
    const len  = 4 + plen;
    const buf  = new Uint8Array(9 + plen);
    const seq  = nextSeq();
    buf[0]=0xAA; buf[1]=0x55; buf[2]=len;
    buf[3]=mountId; buf[4]=(seq>>8)&0xFF; buf[5]=seq&0xFF; buf[6]=cmd;
    if (payload) buf.set(payload, 7);
    const crc = crc16(buf, 2, 7 + plen);
    buf[7+plen]=(crc>>8)&0xFF; buf[8+plen]=crc&0xFF;
    return buf;
}

// ============================================================
//  Blackmagic camera control — the parts that touch no page
// ============================================================
// Ported from pc_app/comms/protocol.py, camera_control_dialog.py,
// camera_advanced_dialog.py and ui/widgets/colour_wheel.py, and run in node
// against them by tools/test_web_camera.py: every command byte for byte, every
// decoded report value for value.  Keep this block free of the DOM so the test
// can lift it out between the two markers.
// BEGIN camera-pure

// Python's round(): a half goes to the EVEN neighbour.  protocol.py rounds with
// it, and Math.round would put some values one count away from the PC app's.
function pyRound(x) {
    const f = Math.floor(x), d = x - f;
    if (d > 0.5) return f + 1;
    if (d < 0.5) return f;
    return (f % 2 === 0) ? f : f + 1;
}
// Python's %: the result takes the divisor's sign.
function pyMod(a, n) { return ((a % n) + n) % n; }

function leBytes(n, width) {
    const out = [];
    for (let i = 0; i < width; i++) out.push((n >> (8 * i)) & 0xFF);
    return out;
}

// Blackmagic data types, from byte 6 of every command and report.
const BMD_VOID = 0, BMD_I8 = 1, BMD_I16 = 2, BMD_I32 = 3, BMD_FIXED16 = 128;

// Signed 5.11 fixed point, clamped rather than wrapped (protocol._fixed16): a
// value past the range would otherwise arrive as a large negative number.
function fixed16(v) {
    return leBytes(Math.max(-32768, Math.min(32767, pyRound(Number(v) * 2048))), 2);
}
function unFixed16(b, o) {
    const v = b[o] | (b[o + 1] << 8);
    return ((v & 0x8000) ? v - 0x10000 : v) / 2048;
}

// One Blackmagic command (protocol.bmd_command).  The length byte is the body
// BEFORE padding — the camera's own reports declare it that way — and the body
// is padded to four bytes.
function bmdCommand(cat, par, type, data) {
    const body = [cat, par, type, 0].concat(data || []);
    const declared = body.length;
    while (body.length % 4) body.push(0);
    return [0xFF, declared, 0, 0].concat(body);
}

// The payload of a CMD_CAM_CONTROL, one per protocol.py pkt_cam_* helper.
function bmdAutofocus()           { return bmdCommand(0, 1, BMD_I8).concat([0, 0, 0, 0]); }
function bmdIso(iso)              { return bmdCommand(1, 14, BMD_I32, leBytes(Math.trunc(iso), 4)); }
function bmdWhiteBalance(k, tint) { return bmdCommand(1, 2, BMD_I16,
                                        leBytes(Math.trunc(k), 2).concat(leBytes(Math.trunc(tint), 2))); }
function _ccQuad(par, r, g, b, y) { return bmdCommand(8, par, BMD_FIXED16,
                                        fixed16(r).concat(fixed16(g), fixed16(b), fixed16(y))); }
function bmdLift(r, g, b, y)      { return _ccQuad(0, r, g, b, y); }
function bmdGamma(r, g, b, y)     { return _ccQuad(1, r, g, b, y); }
function bmdGain(r, g, b, y)      { return _ccQuad(2, r, g, b, y); }
function bmdContrast(pivot, adj)  { return bmdCommand(8, 4, BMD_FIXED16, fixed16(pivot).concat(fixed16(adj))); }
function bmdLumaMix(mix)          { return bmdCommand(8, 5, BMD_FIXED16, fixed16(mix)); }
function bmdHueSat(hue, sat)      { return bmdCommand(8, 6, BMD_FIXED16, fixed16(hue).concat(fixed16(sat))); }
function bmdCcReset()             { return bmdCommand(8, 7, BMD_VOID); }
function bmdFocus(pos)            { return bmdCommand(0, 0, BMD_FIXED16, fixed16(pos)); }
function bmdIris(norm)            { return bmdCommand(0, 3, BMD_FIXED16, fixed16(norm)); }
function bmdAutoIris()            { return bmdCommand(0, 5, BMD_VOID); }
function bmdZoomNorm(norm)        { return bmdCommand(0, 8, BMD_FIXED16, fixed16(norm)); }
function bmdShutterSpeed(den)     { return bmdCommand(1, 12, BMD_I32, leBytes(Math.trunc(den), 4)); }
function bmdAutoWb()              { return bmdCommand(1, 3, BMD_VOID); }
function bmdRestoreAutoWb()       { return bmdCommand(1, 4, BMD_VOID); }
// Media category 10, parameter 1: 0 preview, 2 record.  Five data bytes, the
// trailing four zero, as the known-working remote sends it.
function bmdTransport(mode)       { return bmdCommand(10, 1, BMD_I8, [mode & 0xFF, 0, 0, 0, 0]); }

// protocol.decode_cam_status, for the parameters this page shows.  Anything
// else decodes to {} — an unknown parameter is normal traffic, not an error.
// p is the report as relayed: [4] category [5] parameter [6] type [8+] data.
function decodeCamStatus(p) {
    if (!p || p.length < 8) return {};
    const cat = p[4], par = p[5], d = Array.prototype.slice.call(p, 8), n = d.length;
    const i16 = o => { const v = d[o] | (d[o + 1] << 8); return (v & 0x8000) ? v - 0x10000 : v; };
    const i32 = o => d[o] | (d[o + 1] << 8) | (d[o + 2] << 16) | (d[o + 3] << 24);
    if (cat === 10 && par === 1 && n >= 1) return {transport: d[0], recording: d[0] === 2};
    if (cat === 0 && par === 2 && n >= 2) {
        // An APEX aperture; the f-number is sqrt(2^AV).
        const av = unFixed16(d, 0);
        return {aperture_av: av, f_stop: Number(Math.sqrt(Math.pow(2, av)).toFixed(1))};
    }
    if (cat === 0 && par === 7 && n >= 2) return {zoom_mm: i16(0)};
    if (cat === 1 && par === 14 && n >= 2) {
        const b = [0, 1, 2, 3].map(i => (i < n ? d[i] : 0));
        return {iso: b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)};
    }
    if (cat === 1 && par === 2 && n >= 4) return {white_balance: i16(0), tint: i16(2)};
    if (cat === 1 && par === 12 && n >= 4) return {shutter_speed: i32(0)};
    if (cat === 0) {
        if (par === 0 && n >= 2) return {focus: unFixed16(d, 0)};
        if (par === 3 && n >= 2) return {iris: unFixed16(d, 0)};
        if (par === 8 && n >= 2) return {zoom: unFixed16(d, 0)};
    }
    if (cat === 8) {
        const quad = {0: 'lift', 1: 'gamma', 2: 'gain_cc'};
        if (par in quad && n >= 8) return {[quad[par]]: [0, 2, 4, 6].map(o => unFixed16(d, o))};
        if (par === 4 && n >= 4) return {contrast: [unFixed16(d, 0), unFixed16(d, 2)]};
        if (par === 5 && n >= 2) return {luma_mix: unFixed16(d, 0)};
        if (par === 6 && n >= 4) return {hue_sat: [unFixed16(d, 0), unFixed16(d, 2)]};
    }
    return {};
}

// The camera's own stops, walked rather than added to, so every press lands on
// a value it accepts (protocol.ISO_STEPS; the dialogs' _WB_STEPS and _SHUTTERS).
const ISO_STEPS = [100, 200, 400, 800, 1250, 1600, 3200, 6400, 12800, 25600];
const WB_STEPS  = [2500, 2800, 3000, 3200, 3400, 3600, 4000, 4500, 4800, 5000,
                   5200, 5400, 5600, 6000, 6500, 7000, 7500, 8000, 9000, 10000];
const SHUTTERS  = [24, 25, 30, 48, 50, 60, 100, 120, 125, 200, 250, 500, 1000, 2000];

// camera_control_dialog._step: the next value along, clamped at both ends.  A
// value between stops goes to the nearest one in that direction.
function stepIn(table, current, dir) {
    if (current === null || current === undefined) return null;
    if (dir > 0) {
        const up = table.filter(v => v > current);
        return up.length ? up[0] : table[table.length - 1];
    }
    const down = table.filter(v => v < current);
    return down.length ? down[down.length - 1] : table[0];
}

// colorsys.hsv_to_rgb and rgb_to_hsv, line for line.
function hsvToRgb(h, s, v) {
    if (s === 0) return [v, v, v];
    let i = Math.trunc(h * 6);
    const f = h * 6 - i, p = v * (1 - s), q = v * (1 - s * f), t = v * (1 - s * (1 - f));
    switch (pyMod(i, 6)) {
        case 0:  return [v, t, p];
        case 1:  return [q, v, p];
        case 2:  return [p, v, t];
        case 3:  return [p, q, v];
        case 4:  return [t, p, v];
        default: return [v, p, q];
    }
}
function rgbToHsv(r, g, b) {
    const maxc = Math.max(r, g, b), minc = Math.min(r, g, b), rangec = maxc - minc;
    if (minc === maxc) return [0, 0, maxc];
    const rc = (maxc - r) / rangec, gc = (maxc - g) / rangec, bc = (maxc - b) / rangec;
    const h = (r === maxc) ? bc - gc : (g === maxc) ? 2 + rc - bc : 4 + gc - rc;
    return [pyMod(h / 6, 1), rangec / maxc, maxc];
}

// colour_wheel._hue_to_offsets: a hue as an R/G/B offset centred on zero, so
// the wheel moves the colour BALANCE and the master strip moves the level.
function hueToOffsets(hue, mag) {
    const [r, g, b] = hsvToRgb(pyMod(hue, 1), 1, 1), m = (r + g + b) / 3;
    return [(r - m) * mag, (g - m) * mag, (b - m) * mag];
}
// colour_wheel._hue_unit: the offset's length at magnitude 1, which is not
// constant — the hue ramp is a hexagon, not a circle.
function hueUnit(hue) {
    const [r, g, b] = hsvToRgb(pyMod(hue, 1), 1, 1), m = (r + g + b) / 3;
    return Math.sqrt((r - m) ** 2 + (g - m) ** 2 + (b - m) ** 2) || 1;
}
// ColourWheel._hue_mag: the puck's hue and distance, recovered from the wire
// values, which are what the wheel stores.
function hueMag(r, g, b, centre) {
    const o = [r - centre, g - centre, b - centre];
    const length = Math.sqrt(o[0] * o[0] + o[1] * o[1] + o[2] * o[2]);
    if (length < 1e-9) return [0, 0];
    const lo = Math.min(o[0], o[1], o[2]), rgb = o.map(v => v - lo);
    const top = Math.max(rgb[0], rgb[1], rgb[2]);
    if (top < 1e-9) return [0, 0];
    const h = rgbToHsv(rgb[0] / top, rgb[1] / top, rgb[2] / top)[0];
    return [h, length / hueUnit(h)];
}
// Where a hue sits on the wheel, in screen radians (y down), and back.
// Counter-clockwise from the top, the way the ring is painted: red at the top,
// then yellow, green, cyan, blue and magenta going round to the left — the
// order of a vectorscope.  The puck, the ring and a drag all use these two, so
// the colour under the finger is the colour that is sent.
function wheelAngle(hue) { return -Math.PI / 2 - hue * 2 * Math.PI; }
function wheelHue(dx, dy) { return pyMod((-Math.PI / 2 - Math.atan2(dy, dx)) / (2 * Math.PI), 1); }

// camera_advanced_dialog._Confirmed: a camera-reported number, shown only once
// it is known to be a NEW one.  The camera reports on a rotation of its own, so
// the first aperture after moving the iris is quite often the OLD f-number.
// Gated: wait for the camera to confirm the control it was sent (normalised
// iris), then take the first number heard at or after that.  Ungated (zoom,
// whose control it never reports): wait for the number itself to change.
class Confirmed {
    constructor(gated, tol) {
        this.value = null;
        this._seenAt = 0;
        this._gated = !!gated;
        this._tol = (tol === undefined) ? 0.03 : tol;
        this._sent = null;
        this._before = null;
        this._appliedAt = null;
    }
    markSent(target) {
        if (this._sent === null) this._before = this.value;
        this._sent = (target === undefined || target === null) ? true : target;
        this._appliedAt = null;
    }
    noteSetting(reported, heardAt) {
        if (this._sent === null || this._appliedAt !== null) return;
        if (typeof this._sent !== 'number') return;
        if (Math.abs(reported - this._sent) <= this._tol) this._appliedAt = heardAt;
    }
    offer(value, heardAt) {
        if (heardAt <= this._seenAt) return;          // the stored value again
        this._seenAt = heardAt;
        if (this._sent === null) { this.value = value; return; }
        if (this._gated) {
            if (this._appliedAt !== null && heardAt >= this._appliedAt) {
                this.value = value;
                this._sent = null;
            }
            return;
        }
        if (value !== this._before) { this.value = value; this._sent = null; }
    }
    get confirmed() { return this.value !== null && this._sent === null; }
}
// END camera-pure

// ============================================================
//  Camera and position names — the parts that touch no page
// ============================================================
// The names are the HUB's (shared/names.h), shared with every PC app and
// phone.  Its wire format, byte for byte as the hub and protocol.py write it;
// tools/test_hub_names.py runs this block in node against both.
// BEGIN names-pure

// names_clean() / fit_name(): control characters out, spaces trimmed, and at
// most NAME_MAX_BYTES of UTF-8 — cut at a whole character, never through one.
// The hub does the same to whatever it is sent; doing it here as well means
// the name shown while the edit is in flight is the one that comes back.
function fitName(s, most = NAME_MAX_BYTES) {
    let b = Array.from(new TextEncoder().encode(String(s)))
        .filter(x => x >= 0x20 && x !== 0x7F);
    let a = 0, m = b.length;
    while (a < m && b[a] === 0x20) a++;
    while (m > a && b[m - 1] === 0x20) m--;
    b = b.slice(a, m);
    if (b.length > most) {
        let cut = most;
        while (cut > 0 && (b[cut] & 0xC0) === 0x80) cut--;   // mid-character: back off
        b = b.slice(0, cut);
        while (b.length && b[b.length - 1] === 0x20) b.pop();
    }
    return b;
}
// CMD_NAME_SET payloads for [cam, slot, name] entries — as many as it takes.
// 250, not 256: a packet's length byte counts 4 header bytes as well.
function nameSetPayloads(entries) {
    const out = [];
    let body = [];
    for (const [cam, slot, name] of entries) {
        const raw = fitName(name);
        const e = [cam & 0xFF, slot & 0xFF, raw.length].concat(raw);
        if (body.length + e.length > 250) { out.push(body); body = []; }
        body = body.concat(e);
    }
    if (body.length) out.push(body);
    return out;
}
// CMD_NAMES → {cam, name, slots[]} ("" = no name), or null if malformed.
function parseNames(p) {
    if (!p || p.length < 2) return null;
    const cam = p[0], n = p[1], dec = new TextDecoder();
    const names = [];
    let i = 2;
    for (let k = 0; k < 1 + n; k++) {
        if (i >= p.length) return null;
        const len = p[i];
        if (i + 1 + len > p.length) return null;
        names.push(dec.decode(Uint8Array.from(Array.prototype.slice.call(p, i + 1, i + 1 + len))));
        i += 1 + len;
    }
    return {cam: cam, name: names[0], slots: names.slice(1)};
}
// CMD_NAMES_REV → {rev, named, maxCams, slots, nameMax}, or null.
function parseNamesRev(p) {
    if (!p || p.length < 8) return null;
    return {rev: ((p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]) >>> 0,
            named: p[4], maxCams: p[5], slots: p[6], nameMax: p[7]};
}
// END names-pure

// ---- which cameras this page shows ----
// Those of the location this device is at, one to a row ("Locations", below).  What they
// last were is kept beside it, so that the page opens with the right ones before the hub
// has said a word.
const PLACE_KEY = 'pts.location';
let myLoc     = null;                   // the location chosen on this device
let shownRows = [1, 2, 3, 4, 5];        // 0 for an empty row
try {
    const k = JSON.parse(localStorage.getItem(PLACE_KEY)) || {};
    if (Number.isInteger(k.at)) myLoc = k.at;
    if (Array.isArray(k.cams) && k.cams.length === NUM_ROWS
            && k.cams.every(c => Number.isInteger(c) && c >= 0 && c <= NUM_MOUNTS))
        shownRows = k.cams;
} catch (e) {}
function savePlace() {
    try { localStorage.setItem(PLACE_KEY, JSON.stringify({at: myLoc, cams: shownRows})); }
    catch (e) {}
}
const shownCams = () => shownRows.filter(c => c);
const isShown   = cam => cam > 0 && shownRows.indexOf(cam) >= 0;

// A camera's colour goes by its row, so the top one is green at every location.  Bright
// for arcs and names, as the mounts' own screens (MOUNT_ACCENT_HEX); dark for tiles, as
// the hub's display (C_CAM_BG).
const ROW_ACCENT = ['#A5D6A7', '#90CAF9', '#D4B800', '#80CBC4', '#CE93D8'];
const ROW_BG     = ['#1B3A1D', '#1A2E45', '#332B00', '#002E2A', '#2E1040'];
const camAccent  = cam => isShown(cam) ? ROW_ACCENT[shownRows.indexOf(cam)] : '#888888';
const camBg      = cam => isShown(cam) ? ROW_BG[shownRows.indexOf(cam)]     : '#222222';

let _ptPreset = 2, _szPreset = 2;

function setPreset(which, val, sendToMount) {
    // Always update the local variable so jog packets carry the correct preset immediately.
    if (which === 'pt') _ptPreset = val;
    else                _szPreset = val;
    if (sendToMount) {
        // Send command; visuals will update when the STATUS confirmation arrives from the mount.
        const grp = (which === 'pt') ? GROUP_PAN_TILT : GROUP_SLIDER_ZOOM;
        const p = new Uint8Array(2);
        p[0] = grp; p[1] = val;
        wsSend(buildPkt(selCam, CMD_SET_ACTIVE_PRESET, p));
    } else {
        // Show it: a STATUS arrived, or the camera, view or presence changed.
        // A dial shows a speed only while the mount is connected; otherwise it
        // is off (preset 0, dormant).  It used to start at a lit 2 before
        // anything had been heard, which reads as a mount that is up and
        // working (the operator, 2026-10-14).  Jogs keep the last speed: only
        // the dials go off.  A slider-less mount's slider dial is off too,
        // like a disconnected axis.
        if (!camSt[selCam].connected) val = 0;
        if (which === 'sz' && !camHasSlider(selCam)) val = 0;
        // Landscape arc indicators
        if (which === 'pt' && arcPT) arcPT.update(val);
        if (which === 'sz' && arcSZ) arcSZ.update(val);
        // Portrait speed dials
        if (which === 'pt' && dialPT) dialPT.update(val);
        if (which === 'sz' && dialSZ) dialSZ.update(val);
        // Game-controller view dials
        if (which === 'pt' && gcDialPT) gcDialPT.update(val);
        if (which === 'sz' && gcDialSZ) gcDialSZ.update(val);
        // Extended detail dials

        // Extended positions-page dials
        if (which === 'pt' && extPosDialPT) extPosDialPT.update(val);
        if (which === 'sz' && extPosDialSZ) extPosDialSZ.update(val);
    }
}

// The selected mount's speeds onto every dial: off unless it is connected.
function showSelPresets() {
    const cs = camSt[selCam];
    setPreset('pt', cs.activePtPreset, false);
    setPreset('sz', cs.activeSlPreset, false);
}

// A dial that is off takes no taps: there is no mount to set, or no slider.
function presetDialLive(which) {
    return camSt[selCam].connected && (which !== 'sz' || camHasSlider(selCam));
}

function mkJog(id, pan, tilt, slider, zoom) {
    const p = new Uint8Array(10);
    const v = new DataView(p.buffer);
    v.setInt16(0, clamp(pan),    false);
    v.setInt16(2, clamp(tilt),   false);
    v.setInt16(4, clamp(slider), false);
    v.setInt16(6, clamp(zoom),   false);
    p[8] = _ptPreset;
    p[9] = _szPreset;
    return buildPkt(id, CMD_JOG, p);
}

// Recall by slot index only — mount looks up its own stored coordinates
function mkGotoSlot(id, slot) {
    const p = new Uint8Array(2);
    p[0] = slot & 0xFF;
    p[1] = _ptPreset;
    return buildPkt(id, CMD_GOTO_SLOT, p);
}

function mkEStop(id) { return buildPkt(id, CMD_E_STOP, null); }

function mkSwitchSubject(id, subjId) {
    const p = new Uint8Array(1);
    p[0] = subjId & 0x07;
    return buildPkt(id, CMD_SWITCH_SUBJECT, p);
}

// ◀/▶ with no subject: the slider runs to that end and pan/tilt are left
// alone; choosing a subject on the way takes the aim over.
function mkStartSlide(id, direction, speedPreset) {
    const p = new Uint8Array(2);
    p[0] = direction ? 1 : 0;   // 0 = go left/min, 1 = go right/max
    p[1] = speedPreset;
    return buildPkt(id, CMD_START_SLIDE, p);
}

// The look-at arrows, from either view.  With a subject, a look-at move to that
// end, tracking it.  Without one, a slide (the operator, 2026-10-15: "<> should
// work without a subject selected").  This used to send subject 0 when none was
// chosen — aiming at subject 1 if it was stored, refused if not.
function laArrow(cam, dir) {
    const cs  = camSt[cam];
    const pre = cs.activeSlPreset || 2;
    wsSend(cs.activeLaSubject >= 0 ? mkStartLookAtMove(cam, cs.activeLaSubject, dir, pre)
                                   : mkStartSlide(cam, dir, pre));
}

function mkStartLookAtMove(id, subjId, direction, speedPreset, repeat) {
    // Byte 3 `repeat`: the mount ping-pongs by itself until stopped — the
    // look-at Run.  Left off, a single leg, as it has always been.
    const p = new Uint8Array(repeat ? 4 : 3);
    p[0] = subjId & 0x07;
    p[1] = direction;     // 0 = go left/min, 1 = go right/max
    p[2] = speedPreset;
    if (repeat) p[3] = 1;
    return buildPkt(id, CMD_START_LOOK_AT_MOVE, p);
}

function mkGetConfig(id)   { return buildPkt(id, CMD_GET_CONFIG, null); }
function mkGetState(id)    { return buildPkt(id, CMD_GET_STATE, null); }
function mkGetSubjects(id) { return buildPkt(id, CMD_GET_SUBJECTS, null); }

// ---- Pairing management (reads/writes the hub's mount table; nothing local) ----
let mountTable   = [];      // per camera [6 MAC bytes]; empty until the first MOUNT_TABLE
let mountRoute = [];      // per-cam: 0 = direct, N = relayed by satellite N
// Satellite slot -> location name, so a relayed mount reads "via Foyer" rather
// than "via SAT 2".  The hub has broadcast these all along -- CMD_SAT_NAMES,
// _ws.binaryAll -- and this page was the one client ignoring them, which is why
// it disagreed with the PC app about the same rig.  A slot that never named
// itself stays absent so the number shows through rather than a blank.
let satNames = {};
let pairConflict = null;    // {cam, newMac[6], oldMac[6]} while a conflict is live

function macStr(m) {
    return (m && m.some(b => b))
        ? m.map(b => b.toString(16).padStart(2, '0')).join(':') : null;
}
function reqMountTable() { wsSend(buildPkt(0xFE, CMD_GET_MOUNT_TABLE, null)); }
function pairForget(cam) { wsSend(buildPkt(0xFE, CMD_PAIR_FORGET, [cam])); }
function pairDecide(cam, decision) {
    const mac = (pairConflict && pairConflict.cam === cam)
        ? pairConflict.newMac : [0, 0, 0, 0, 0, 0];
    wsSend(buildPkt(0xFE, CMD_PAIR_DECIDE, [cam, decision & 1, ...mac]));
    // The hub echoes an updated table + a cam=0 dismiss, which clears the UI.
}

function refreshMounts() {
    const el = document.getElementById('ext-mnt-list');
    if (!el) return;
    const row = i => {
        const mac = macStr(mountTable[i - 1]), via = mountRoute[i - 1];
        return '<div class="mnt-row">'
           +   '<span class="mnt-dot" style="background:' + camAccent(i) + '"></span>'
           // The number first: pairing is about which mount is which number.
           +   '<span class="mnt-cam">CAM ' + i
           +     (camNames[i] && camNames[i].name
                    ? '<small>' + escHtml(camNames[i].name) + '</small>' : '')
           +   '</span>'
           +   '<span class="mnt-mid"><span class="mnt-mac' + (mac ? '' : ' un') + '">'
           +     (mac || '— unpaired —') + '</span>'
           +     (via ? '<span class="mnt-via">via ' + escHtml(satNames[via] || 'SAT ' + via)
                        + '</span>' : '')
           +   '</span>'
           +   (mac ? '<button class="mnt-forget" data-cam="' + i + '">Forget</button>'
                    : '<span class="mnt-forget-sp"></span>')
           + '</div>';
    };
    // This location's cameras, and then every other mount the hub knows, under the
    // location it is at.
    let h = (locList().length > 1 ? '<p class="mnt-where">' + escHtml(locLabel(locs[shownLoc])) + '</p>' : '')
          + shownCams().map(row).join('');
    let more = mountTable.map((mac, i) => i + 1).filter(i => macStr(mountTable[i - 1]) && !isShown(i));
    const group = (title, cams) => {
        if (cams.length) h += '<p class="mnt-where">' + escHtml(title) + '</p>' + cams.map(row).join('');
        more = more.filter(i => cams.indexOf(i) < 0);
    };
    locList().forEach(l => group(locLabel(l), more.filter(i => l.cams.indexOf(i) >= 0)));
    group('At no location yet', more);
    if (setHtml(el, h))
        el.querySelectorAll('.mnt-forget').forEach(b =>
            b.addEventListener('click', () => pairForget(parseInt(b.dataset.cam, 10))));
}

// ============================================================
//  On air (red) and on preview (green)
// ============================================================
// The hub says it, from the switcher or from OSC: shared/on_air.h has the layouts.
const AIR_PREVIEW = 1, AIR_PROGRAM = 2;
const AIR_OLD_MS  = 15000;              // not heard for this long: no borders
const AIR_ATEM    = 1, AIR_OSC = 2;     // who says so, one or more; 4 is the test
let onAir = null;                       // {who, pgm, pvw, at}

function airOf(cam) {
    if (!onAir || !onAir.who || cam < 1 || Date.now() - onAir.at >= AIR_OLD_MS) return 0;
    return (onAir.pgm >>> (cam - 1)) & 1 ? AIR_PROGRAM
         : (onAir.pvw >>> (cam - 1)) & 1 ? AIR_PREVIEW : 0;
}
function _airMark(el, what) {
    el.classList.toggle('on-pgm', what === AIR_PROGRAM);
    el.classList.toggle('on-pvw', what === AIR_PREVIEW);
}
// data-air="N" stands for camera N.  The phone screens move the chosen camera, so
// they have a frame round the whole of them for that one.
function refreshAir() {
    document.querySelectorAll('[data-air]').forEach(
        el => _airMark(el, airOf(parseInt(el.dataset.air, 10))));
    _airMark(document.getElementById('air-frame'), _extActive ? 0 : airOf(selCam));
}
setInterval(refreshAir, 1000);          // too old to be true is a change as well

// ============================================================
//  Locations: a concert hall, its foyer (shared/locations.h)
// ============================================================
// The hub keeps them for every screen: a name, the switcher's address, and up to five
// cameras with the input each is on.  Which of them this device is at, it keeps itself.
const LOC_ASK = 0, LOC_SET = 1, LOC_REMOVE = 2, LOC_TEST = 3;
const LOC_MAX = 4, LOC_NAME_BYTES = 16, LOC_FIXED = 19;     // FIXED: settings before the name
const ATEM_CALLING = 1, ATEM_FULL = 2, ATEM_CONNECTED = 3;  // the hub's link to the switcher
let locs      = {};         // number -> as the hub last said it
let shownLoc  = null;       // the one whose cameras are shown
let _locThere = 0;          // which ones there are, bit 0 for number 0
let _locKnown = false;      // they have all been heard, once since the page opened
let _locTries = 0;          // questions since this connection was made
let _locSince = 0;          // the first of them, until the hub answers

const locList  = () => Object.values(locs);                 // by their numbers
const locAll   = () => _locThere && locList().reduce((m, l) => m | 1 << l.no, 0) === _locThere;
const locLabel = l => l.name || 'Location ' + (l.no + 1);

function locParse(p) {
    const a = 6 + p[5];                         // the settings, behind the switcher's name
    if (p.length < 6 || p.length < a + LOC_FIXED || p[0] >= LOC_MAX) return null;
    const words = (from, to) => new TextDecoder().decode(p.subarray(from, to));
    const ip = Array.from(p.subarray(a, a + 4)), inputs = [];
    for (let i = 0; i < NUM_ROWS; i++) inputs.push((p[a + 9 + 2 * i] << 8) | p[a + 10 + 2 * i]);
    return {no: p[0], there: p[1], state: p[3], who: p[4], switcher: words(6, a),
            ip: ip.some(b => b) ? ip.join('.') : '', cams: Array.from(p.subarray(a + 4, a + 9)),
            inputs: inputs, name: words(a + LOC_FIXED)};
}

function locHeard(l) {
    locs[l.no] = l;
    _locThere = l.there;
    _locSince = 0;
    for (const n in locs) if (!(_locThere >> n & 1)) delete locs[n];
    if (!locAll()) return;                      // the others are on their way
    const gone = shownLoc !== null && !locs[shownLoc];
    if (locs[myLoc])          shownLoc = myLoc;
    else if (!locs[shownLoc]) shownLoc = locList()[0].no;
    showRows(locs[shownLoc].cams);
    refreshPlace();
    // Several, and nobody has told this device at which one it is.  Not when a second one
    // is set up while the page is in use: the question covers the controls.
    const ask = !locs[myLoc] && (gone || !_locKnown);
    if (ask || placesOpen()) openPlaces();
    _locKnown = true;
    if (locs[_locAdded]) { const n = _locAdded; _locAdded = null; lookAtLoc(n); }
    else if (locs[_locLook]) fillLocBox();
    else lookAtLoc(shownLoc);
    if (mountsShown()) { refreshMounts(); askMoreNames(); }
}

// Asked at the start until the hub has said them all, which a hub from before the
// locations never does, and while somebody looks at them.
function locAsk() {
    if (!_locSince) _locSince = Date.now();
    _locTries++;
    wsSend(buildPkt(HUB_SENTINEL, CMD_LOCATION, [LOC_ASK]));
    refreshLocBox();
}
setInterval(() => {
    if (mountsShown() || (_up && !locAll() && _locTries < 8)) locAsk();
}, 2000);

// ---- where this device is ----
function chooseLoc(no) {
    myLoc = shownLoc = no;
    savePlace();
    closePlaces();
    showRows(locs[no].cams);
    refreshPlace();
    refreshLocBox();
    if (mountsShown()) refreshMounts();
}
let _up = false;            // connected to the hub
function refreshPlace() {
    const l = _up && locList().length > 1 && locs[shownLoc];
    ['p-stat', 'l-stat', 'gc-stat'].forEach(id => {
        const el = document.getElementById(id);
        el.textContent = !_up ? 'Reconnecting…' : l ? locLabel(l) : 'Connected to hub';
        el.parentElement.classList.toggle('pick', !!l);
    });
    const b = document.getElementById('ext-place');
    b.textContent = l ? locLabel(l) : '';
    b.hidden = !l;
}
function placesOpen() { return document.getElementById('place-sheet').classList.contains('show'); }
function openPlaces() {
    if (locList().length < 2) { closePlaces(); return; }
    if (!placesOpen()) letGo();             // it covers the sticks
    const box = document.getElementById('place-list');
    const h = locList().map(l => {
        const cams = l.cams.filter(c => c).join(', ');
        return '<button class="place-btn' + (l.no === myLoc ? ' on' : '') + '" data-no="' + l.no
             + '">' + escHtml(locLabel(l))
             + '<small>' + (cams ? 'Camera ' + cams : 'No cameras yet') + '</small></button>';
    }).join('');
    if (setHtml(box, h))
        box.querySelectorAll('button').forEach(b =>
            b.addEventListener('click', () => chooseLoc(parseInt(b.dataset.no, 10))));
    document.getElementById('place-sheet').classList.add('show');
}
function closePlaces() { document.getElementById('place-sheet').classList.remove('show'); }

// Everything that moves the chosen camera lets go of it, and so it stops.
function letGo() {
    [pHslZoom, pHslSlider, pJoy, hslZoom, hslSlider, joyRight, extPosHslZoom, extPosHslSlider,
     extPosJoy, mvHslZoom, mvHslSlider, mvJoy].forEach(w => w && w.cancel && w.cancel());
    _padRest = true;
    _padDrive = false;
    _jr.x = _jr.y = _jl.x = _jl.y = 0;
    _stopJogLoop();
}

// Other cameras on this page: their rows, buttons and pages.  Nothing that was meant for
// one of the old ones goes on with one of the new.
function showRows(cams) {
    if (String(cams) === String(shownRows)) { savePlace(); return; }
    const stays = selCam > 0 && cams.indexOf(selCam) >= 0;
    setUiMode('move');
    setRunMode(false);
    _extSetMode = _extClearMode = _extLaSetMode = false;
    if (!stays) { letGo(); hideCalibSheet(); }
    shownRows = cams.slice();
    savePlace();
    if (!stays) selCam = shownCams().find(i => camSt[i].connected) || shownCams()[0] || 0;
    closeHome();
    CAM_BARS.forEach(makeCamBtns);
    buildExtPositionsTable();
    buildExtConfig();
    buildCamRows();
    buildCamPicker();
    selectCam(selCam);
    if (!isShown(_advCam)) advSelect(selCam);
    if (_extActive) showExtPage(_extPage);
    if (camPanelShown()) camShowMode(_camMode);
    askNames(shownCams());
}

// ---- the box in Config > Mounts ----
let _locLook  = null;       // the one in the fields
let _locAdded = null;       // one just asked for, to be shown when it is there
let _locWrong = '';         // why what is in the fields was not sent

function mountsShown() { return _extActive && _extPage === 'config' && _cfgSub === 'mounts'; }

// Name, address, five cameras, five inputs.
function locFields() {
    return Array.from(document.querySelectorAll('#loc-name, #loc-ip, #loc-cams input'));
}
function buildLocBox() {
    const box = document.getElementById('loc-cams');
    const line = (label, most) => {
        box.insertAdjacentHTML('beforeend', '<span>' + label + '</span>');
        for (let i = 0; i < NUM_ROWS; i++)
            box.insertAdjacentHTML('beforeend', '<input type="number" min="0" max="' + most
                + '" inputmode="numeric" placeholder="none" aria-label="' + label + ', row '
                + (i + 1) + '" disabled>');
    };
    box.innerHTML = '<span></span>' + ROW_ACCENT.map(c => '<b style="color:' + c + '"></b>').join('');
    line('Camera number', NUM_MOUNTS);
    line('On input', 99);
    locFields().forEach(el => {
        el.addEventListener('input',  () => { el.typing = true; });
        el.addEventListener('change', locSend);
    });
    document.getElementById('loc-here').addEventListener('change', () => chooseLoc(_locLook));
    document.getElementById('loc-remove').addEventListener('click', () => {
        const l = locs[_locLook];
        if (l && confirm('Remove ' + locLabel(l) + ' from the hub, for every screen?\n'
                         + 'Its cameras stay paired, and can be put at another one.'))
            wsSend(buildPkt(HUB_SENTINEL, CMD_LOCATION, [LOC_REMOVE, l.no]));
    });
    document.getElementById('loc-test').addEventListener('click',
        () => wsSend(buildPkt(HUB_SENTINEL, CMD_LOCATION, [LOC_TEST, _locLook])));
    refreshLocBox();
}
// Another one into the fields.
function lookAtLoc(no) {
    _locLook  = no;
    _locWrong = '';
    locFields().forEach(el => { el.typing = false; });
    fillLocBox();
    if (mountsShown()) askMoreNames();
}
// What the hub said, into the fields: not over one somebody is typing in, nor over one
// whose content could not be sent.
function fillLocBox() {
    const l = locs[_locLook], els = locFields();
    if (l)
        [l.name, l.ip].concat(l.cams, l.inputs).forEach((v, i) => {
            if (!els[i].typing) els[i].value = v || '';
        });
    refreshLocBox();
}
function addLoc() {
    let no = 0;
    while (locs[no]) no++;
    _locAdded = no;
    wsSend(buildPkt(HUB_SENTINEL, CMD_LOCATION,
                    [LOC_SET, no].concat(locBytes({ip: '', cams: [0, 0, 0, 0, 0],
                                                   inputs: [0, 0, 0, 0, 0], name: ''}))));
}

// Four bytes, 0.0.0.0 for an empty field, or null.
function ipBytes(text) {
    const t = text.trim().replace(/,/g, '.');      // a number pad may have only the comma
    if (!t) return [0, 0, 0, 0];
    const b = /^\d{1,3}(\.\d{1,3}){3}$/.test(t) ? t.split('.').map(Number) : [256];
    return b.every(v => v < 256) ? b : null;
}
// The settings as the hub keeps them.
function locBytes(l) {
    const p = ipBytes(l.ip).concat(l.cams);
    l.inputs.forEach(n => p.push(n >> 8, n & 0xFF));
    return p.concat(fitName(l.name, LOC_NAME_BYTES));
}
// What the fields say goes to the hub, if it is something new.
function locSend() {
    const was = locs[_locLook], els = locFields();
    if (was) {
        const no = (el, most) => Math.max(0, Math.min(most, parseInt(el.value, 10) || 0));
        const l = {name: els[0].value, ip: els[1].value,
                   cams:   els.slice(2, 2 + NUM_ROWS).map(el => no(el, NUM_MOUNTS)),
                   inputs: els.slice(2 + NUM_ROWS).map(el => no(el, 99))};
        const twice = l.cams.find((c, i) => c && l.cams.indexOf(c) !== i);
        _locWrong = !ipBytes(l.ip) ? 'That is not an address: four numbers with dots between them.'
                  : twice          ? 'Camera ' + twice + ' is there twice.' : '';
        if (!_locWrong) {
            els.forEach(el => { el.typing = false; });
            if (String(locBytes(l)) !== String(locBytes(was)))
                wsSend(buildPkt(HUB_SENTINEL, CMD_LOCATION, [LOC_SET, was.no].concat(locBytes(l))));
        }
    }
    refreshLocBox();
}

// Everything round the fields.
function refreshLocBox() {
    const l = locs[_locLook], all = locList(), $ = id => document.getElementById(id);
    // A field that is left by a tap on one of these has sent its change before that tap.
    const tab = (cls, no, text) =>
        '<button class="' + cls + '" data-no="' + no + '">' + escHtml(text) + '</button>';
    const tabs = all.map(o => tab(o.no === _locLook ? 'active' : '', o.no, locLabel(o))).join('')
               + (all.length && all.length < LOC_MAX ? tab('add', -1, '+ Add') : '');
    if (setHtml($('loc-tabs'), tabs))
        $('loc-tabs').querySelectorAll('button').forEach(b => {
            const no = parseInt(b.dataset.no, 10);
            b.addEventListener('click', () => no < 0 ? addLoc() : lookAtLoc(no));
        });
    $('loc-several').hidden = all.length < 2;
    $('loc-here').checked = $('loc-here').disabled = !!l && l.no === shownLoc;
    $('loc-name').placeholder = l ? 'Location ' + (l.no + 1) : '';
    document.querySelectorAll('#loc-cams b').forEach((b, i) => {
        b.textContent = l && l.cams[i] ? camName(l.cams[i]) : '—';
    });
    locFields().forEach(el => { el.disabled = !l; });
    $('loc-test').disabled = !l || !!(l.who & (AIR_ATEM | AIR_OSC));    // never over what really is

    const [text, col] = locSays(l);
    $('loc-state').textContent = text;
    $('loc-state').style.color = col;
}
function locSays(l) {
    const DIM = 'var(--dim)', RED = 'var(--red-lit)', GREEN = 'var(--green-lit)', AMBER = '#e0a030';
    if (!_up) return ['No connection to the hub.', DIM];
    if (!l) return _locSince && Date.now() - _locSince > 5000
        ? ['The hub does not answer this. It needs newer firmware.', AMBER] : ['', DIM];
    if (_locWrong) return [_locWrong, RED];
    if (l.state === ATEM_CONNECTED) return ['Connected to ' + (l.switcher || 'the switcher') + '.', GREEN];
    if (l.state === ATEM_CALLING) return ['No answer from ' + l.ip + '. The hub goes on asking.', AMBER];
    if (l.state === ATEM_FULL)
        return [l.ip + ' has no connection free: too many programs and panels use it at once.', RED];
    if (l.who & AIR_OSC) return ['Told over OSC.', GREEN];
    return ['Nobody says what is on air here: no borders.', DIM];
}

function renderConflict() {
    const sheet = document.getElementById('pair-sheet');
    if (!sheet) return;
    if (!pairConflict) { sheet.style.display = 'none'; return; }
    const c = pairConflict, oldM = macStr(c.oldMac);
    document.getElementById('pair-detail').innerHTML =
        'A new device <b>' + macStr(c.newMac) + '</b> is claiming <b>CAM ' + c.cam + '</b>'
        + (oldM ? ', which is currently paired to <b>' + oldM + '</b>.' : '.')
        + '<br><br><b>Replace</b> binds the new device to CAM ' + c.cam
        + '; <b>Ignore</b> keeps the current one.';
    sheet.style.display = 'flex';
}
function mkSetSpeedPreset(id, group, preset, speed, accel) {
    const p = new Uint8Array(10);
    p[0]=group; p[1]=preset;
    p[2]=(speed>>24)&0xFF; p[3]=(speed>>16)&0xFF; p[4]=(speed>>8)&0xFF; p[5]=speed&0xFF;
    p[6]=(accel>>24)&0xFF; p[7]=(accel>>16)&0xFF; p[8]=(accel>>8)&0xFF; p[9]=accel&0xFF;
    return buildPkt(id, CMD_SET_SPEED_PRESET, p);
}

// tiltDeg omitted or null sends the FLAGS ONLY, which the mount reads as
// "tilt unchanged".  That matters: a flag toggle must not carry a tilt of 0
// just because this page has not been told the real one yet.
function mkSetOrientation(id, oriByte, tiltDeg) {
    if (tiltDeg === undefined || tiltDeg === null) {
        const p = new Uint8Array(1); p[0] = oriByte & 0xFF;
        return buildPkt(id, CMD_SET_ORIENTATION, p);
    }
    const t = Math.round(tiltDeg * 10) & 0xFFFF;   // int16, tenths of a degree
    const p = new Uint8Array(3);
    p[0] = oriByte & 0xFF;
    p[1] = (t >> 8) & 0xFF;
    p[2] = t & 0xFF;
    return buildPkt(id, CMD_SET_ORIENTATION, p);
}

// The mount's own threshold, as its CONFIG_REPORT said.  0 leaves it to the mount: that
// report has not come yet.
function stallThreshold(id, axis) {
    return (axis === AXIS_SLIDER ? camSt[id].slThresh : camSt[id].zmThresh) || 0;
}

// CMD_FIND_LIMITS: 2 bytes — axis (1B) + stall threshold (1B).  Measures the
// full travel of the axis (both ends), where Find Home only seeks the min end.
function mkFindLimits(id, axis) {
    const p = new Uint8Array(2); p[0] = axis; p[1] = stallThreshold(id, axis);
    return buildPkt(id, CMD_FIND_LIMITS, p);
}

// CMD_FIND_HOME: 2 bytes — axis (1B) + stall threshold (1B)
function mkFindHome(id, axis) {
    const p = new Uint8Array(2); p[0] = axis; p[1] = stallThreshold(id, axis);
    return buildPkt(id, CMD_FIND_HOME, p);
}

// CMD_SET_STALL_THRESHOLD: 2 bytes — axis (1B) + threshold (1B, 0–255)
function mkSetStallThreshold(id, axis, threshold) {
    const p = new Uint8Array(2); p[0] = axis; p[1] = threshold & 0xFF;
    return buildPkt(id, CMD_SET_STALL_THRESHOLD, p);
}

// CMD_SET_REF: SET_REF_MANUAL makes the current pan/tilt 0° / 0°; a subject
// 0-7 works the reference out from that stored subject instead.  The sentinel
// must not be masked: masked to 0-7 it named subject 7, and this button sent
// subject 0, so Set Ref 0/0 never set anything from here (2026-10-15).
function mkSetRef(id, subjId) {
    const p = new Uint8Array(1);
    p[0] = (subjId === SET_REF_MANUAL) ? SET_REF_MANUAL : (subjId & 0x07);
    return buildPkt(id, CMD_SET_REF, p);
}

function mkAddSubjectStart(id, subjId, name) {
    const p = new Uint8Array(17);
    p[0] = subjId & 0x07;
    const enc = new TextEncoder().encode(name.substring(0, 16));
    p.set(enc, 1);
    return buildPkt(id, CMD_ADD_SUBJECT_START, p);
}
function mkAddSubjectSetA(id)  { return buildPkt(id, CMD_ADD_SUBJECT_SET_A, null); }
function mkAddSubjectSetB(id)  { return buildPkt(id, CMD_ADD_SUBJECT_SET_B, null); }
function mkAddSubjectAbort(id) { return buildPkt(id, CMD_ADD_SUBJECT_ABORT, null); }

function mkStorePos(id, slot) {
    const p = new Uint8Array(1); p[0] = slot;
    return buildPkt(id, CMD_STORE_POS, p);
}

function mkClearPos(id, slot) {
    const p = new Uint8Array(1); p[0] = slot;
    return buildPkt(id, CMD_CLEAR_POS, p);
}

function clamp(v) { return Math.max(-1000, Math.min(1000, Math.round(v))); }

// ============================================================
//  State
// ============================================================
let selCam = shownCams()[0] || 0;
let uiMode = 'move';  // 'move' | 'set' | 'edit' | 'clear'

function makeCamState() {
    return {
        connected:        false,
        state:            0,      // MountState from STATUS
        flags:            0,
        activePtPreset:   2,
        activeSlPreset:   2,
        slotOccupied:     0,      // bitmask bits 0-9: slot has stored position
        slotAt:           0,      // bitmask bits 0-9: currently AT that slot
        targetSlot:       0xFF,   // slot being moved to (0xFF = none) — from Teensy STATUS
        activeLaSubject:  -1,     // look-at mode: locally selected subject index (-1 = none)
        laArrow:          null,   // null=idle, 'left'=◀ moving, 'right'=▶ moving, 'left-done', 'right-done'
        calibPhase:        0,      // current CALIB_PROMPT phase (0 = idle)
        calibSubjectId:   -1,      // subject slot being calibrated
        oriByte:          null,    // orientation flags byte from CONFIG_REPORT (null = not yet received)
        ptPresets:        null,    // [{spd,acc}×4] from CONFIG_REPORT, null until received
        slPresets:        null,    // [{spd,acc}×4] from CONFIG_REPORT, null until received
        zmPreset:         null,    // {spd,acc} from CONFIG_REPORT, null until received
        sliderTilt:       null,    // rail inclination in degrees from CONFIG_REPORT
                                   // (null until received).  Read-only here — set
                                   // in the PC app; shown so the value in force is
                                   // visible from the phone.
        slThresh:         null,    // slider StallGuard threshold (0–255) from CONFIG_REPORT
        zmThresh:         null,    // zoom   StallGuard threshold (0–255) from CONFIG_REPORT
        runFlags:         null,    // STATUS byte [10]: the mount's runs, or null
                                   // for bridge firmware from before them
        homing:           makeHoming(),
        subjects:         0,       // how many it has been taught, from SUBJECT_LIST
    };
}

function camIsLookAt(cam) {
    return !!(camSt[cam].flags & FLAG_HAS_SLIDER) && !!(camSt[cam].flags & FLAG_LOOK_AT_MODE);
}

// Slider-less mounts show their slider dial dormant (preset 0 — the same look as
// a disconnected axis) and ignore taps on it, matching the PC app and the hub
// display.  A live, tappable slider speed for an axis that isn't fitted is a lie.
function camHasSlider(cam) {
    return !!(camSt[cam].flags & FLAG_HAS_SLIDER);
}

// ---- Homed? ----
// A mount says neither "homed" nor "not homed".  pc_app/comms/homing.py tells what does say
// it, and works it out in the same way.
const HOME_NOT = 0, HOME_RUNNING = 1, HOME_YES = 2, HOME_FAILED = 3;
const HOME_STARTS_MS = 6000;    // asked for, and not begun by then: it got lost
const HOME_ENDS_MS   = 1500;    // not at it any more for so long, without a word: broken off
const HOME_AXES      = [AXIS_ZOOM, AXIS_SLIDER];

function makeHoming() {
    const one = () => ({asked: 0,          // when, while it goes on
                        inside: null,      // are its limits inside the stops?  null: none known
                        tells: false,      // limits of the kind that say it
                        heard: false,      // HOME_COMPLETE
                        failed: false});
    return {atIt: 0, [AXIS_ZOOM]: one(), [AXIS_SLIDER]: one()};
}

function homed(cam, axis) {
    const h = camSt[cam].homing[axis];
    return h.asked  ? HOME_RUNNING
         : h.failed ? HOME_FAILED
         : h.inside || (h.heard && (h.inside === null || !h.tells)) ? HOME_YES : HOME_NOT;
}

function homingAsked(cam, axis) {
    const h = camSt[cam].homing[axis];
    h.failed = false;
    if (!h.asked) h.asked = Date.now();
    showHome(cam);
}

// What the mount says its limits are.  `ended`: at the end of a find, or of a homing that
// came to nothing.
function homingLimits(cam, axis, low, high, ended) {
    const h = camSt[cam].homing[axis];
    h.inside = null;
    if (low || high) {
        h.inside = low > 0 || high < 0;
        if (h.inside) h.tells = true;
        h.failed = false;
    } else if (ended) {
        h.failed = true;
        h.heard  = false;
    }
    if (ended) h.asked = 0;
}

function homingComplete(cam, axis) {
    const h = camSt[cam].homing[axis];
    h.asked = 0;
    if (!h.failed) { h.heard = true; h.inside = null; }   // moved: until it says where to
}

// One that an E-STOP broke off, and one that never began, end without a word.
function homingOver(cam, now) {
    const cs = camSt[cam], hs = cs.homing;
    if (cs.state === STATE_FINDING_LIMITS) hs.atIt = now;
    for (const axis of HOME_AXES) {
        const h = hs[axis];
        if (h.asked && (hs.atIt >= h.asked ? now - hs.atIt > HOME_ENDS_MS
                                           : now - h.asked > HOME_STARTS_MS)) {
            h.asked = 0;
            wsSend(mkGetState(cam));
        }
    }
}

function findHome(cam, axis) {
    if (!camSt[cam].connected) return;
    wsSend(mkFindHome(cam, axis));
    homingAsked(cam, axis);
}

// Another 0/0 changes where every subject of the camera is looked for: one tap beside the
// button that was meant must not do it.  Without a reference there are none: the mount has
// restarted since they were counted.
function setRefHere(cam) {
    const cs = camSt[cam], n = cs.subjects;
    if (!cs.connected) return;
    if (n && (cs.flags & FLAG_REF_SET)
          && !confirm(camName(cam) + ' has ' + (n === 1 ? 'a subject' : n + ' subjects')
                      + ' taught, aimed from the 0/0 it has now.\n\nWith another 0/0 it will miss '
                      + 'them, unless it points exactly where it did then.\n\nMake this 0/0?')) return;
    wsSend(mkSetRef(cam, SET_REF_MANUAL));
}

// ---- the popup ----
const HOLD_MS = 500;
let _homeCam = 0;               // whose it is, while it is open

function openHome(btn, cam) {
    _homeCam = cam;
    btn.classList.add('held');
    document.body.classList.add('home-open');
    const pop = document.getElementById('home-pop'), name = document.getElementById('home-name');
    pop.style.background  = camBg(cam);
    pop.style.borderColor = name.style.color = camAccent(cam);
    name.textContent = camName(cam);
    pop.classList.add('show');
    showHome(cam);
    // Under the cameras' buttons.  Over them where there is no room, as in the Extended view,
    // and beside them where they stand one under the other.
    const b = btn.getBoundingClientRect(), bar = btn.parentElement.getBoundingClientRect(),
          w = pop.offsetWidth, h = pop.offsetHeight, gap = 6,
          right = window.innerWidth - gap, bottom = window.innerHeight - gap;
    let x = Math.max(bar.left, Math.min(b.left + (b.width - w) / 2, bar.right - w)),
        y = bar.bottom + gap;
    if (bar.height > bar.width) { x = bar.left - w - gap; y = b.top; }
    else if (y + h > bottom)    y = bar.top - h - gap;
    pop.style.left = Math.max(gap, Math.min(x, right - w)) + 'px';
    pop.style.top  = Math.max(gap, Math.min(y, bottom - h)) + 'px';
    // What it has not said, or what has changed since: one may have restarted meanwhile.
    wsSend(mkGetState(cam));
    wsSend(mkGetSubjects(cam));
    if (camSt[cam].oriByte === null) wsSend(mkGetConfig(cam));
}

function closeHome() {
    if (!_homeCam) return;
    _homeCam = 0;
    document.body.classList.remove('home-open');
    document.querySelectorAll('.cam-btn.held').forEach(b => b.classList.remove('held'));
    document.getElementById('home-pop').classList.remove('show');
}

function showHome(cam) {
    if (!cam || cam !== _homeCam) return;
    const cs = camSt[cam], LOOK = {[HOME_RUNNING]: 'busy' + (_flashOn ? '' : ' flash-off'),
                                   [HOME_YES]: 'done', [HOME_FAILED]: 'failed'};
    const show = (id, there, how) => {
        const b = document.getElementById(id);
        b.disabled  = !there;
        b.className = 'home-btn ' + (there && LOOK[how] || '');
    };
    // One that zooms over LANC, and one without a slider, home nothing.
    show('home-zm',  !(cs.oriByte & ORI_LANC_ZOOM), homed(cam, AXIS_ZOOM));
    show('home-sl',  camHasSlider(cam),             homed(cam, AXIS_SLIDER));
    show('home-ref', true, cs.flags & FLAG_REF_SET ? HOME_YES : HOME_NOT);
}

// It opens where a press would have selected the camera, and then letting go is no press.
// A click with the right button does the same, and so does what Android makes of a hold.
function holdForHome(btn, cam, selects) {
    let timer = 0;
    const no = () => clearTimeout(timer);
    const open = () => {
        no();
        if (!camSt[cam].connected || !selects()) return;
        btn._held = true;
        openHome(btn, cam);
    };
    btn.addEventListener('pointerdown', e => {
        btn._held = false;
        no();
        if (e.button === 0) timer = setTimeout(open, HOLD_MS);
    });
    btn.addEventListener('pointermove', e => {          // a finger that has slid off it
        const r = btn.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) no();
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(t => btn.addEventListener(t, no));
    btn.addEventListener('contextmenu', e => { e.preventDefault(); open(); });
}

// Of every camera, shown or not.  Number 0 is no camera: never connected, and what
// selCam is at a location that has none.
const camSt = {};
for (let i = 0; i <= NUM_MOUNTS; i++) camSt[i] = makeCamState();

const _stTime = {};

// ---- Blackmagic camera, per mount ----
// What the camera has SAID and what this page has SENT, kept apart and merged
// newest-first (camKnown), as mount_manager.cam_known() does.  "The camera
// always wins" does not work: it reports only some parameters and then falls
// silent, so an old report would pull a control back every time it redrew.
function makeCamCtl() {
    return {
        link:  undefined,   // from the mount's health: undefined = not heard yet,
                            // null = no camera support, 'unpaired', false = off,
                            // true = ready
        heard: {}, heardAt: {},     // the camera's reports, by decodeCamStatus key
        sent:  {}, sentAt:  {},     // what this page sent, under the same keys
    };
}
const camCtl = {};
for (let i = 0; i <= NUM_MOUNTS; i++) camCtl[i] = makeCamCtl();

function camKnown(m) {
    const c = camCtl[m], known = Object.assign({}, c.sent);
    for (const k in c.heard)
        if (!(k in known) || (c.heardAt[k] || 0) >= (c.sentAt[k] || 0)) known[k] = c.heard[k];
    return known;
}
// Fire and forget: the Blackmagic protocol acknowledges nothing.  `notes` is
// what was sent, under the names the camera would report it by.
function camSend(m, bytes, notes) {
    if (notes) {
        const c = camCtl[m], now = performance.now();
        for (const k in notes) { c.sent[k] = notes[k]; c.sentAt[k] = now; }
    }
    wsSend(buildPkt(m, CMD_CAM_CONTROL, bytes));
}
// Which of the PC app's states this camera is in.  Each wants a different
// action — reflash, pair one, go and switch it on, nothing — so they are named
// rather than folded into a greyed-out button.
function camLinkState(m) {
    if (!camSt[m].connected) return 'nomount';
    const l = camCtl[m].link;
    if (l === undefined) return 'checking';
    if (l === null)      return 'nobuild';
    if (l === 'unpaired') return 'unpaired';
    return l ? 'ready' : 'off';
}

// ---- Camera and position names: the HUB's, shared by every device ----
// Until 2026-09-26 each phone kept its own position names in browser storage,
// so two phones and the PC could call one shot three things.  The hub keeps
// them now (shared/names.h) and tells every client each change.
//
// Keyed by camera NUMBER.  The page asks for those of the cameras it shows, and
// keeps whatever the hub sends for any other.
const camNames = {};            // cam -> {name, slots[]} as the hub last said
let _namesRev = null;           // the hub's rev, from CMD_NAMES_REV
let _namesWant = new Set();     // cameras asked for and not yet heard
let _namesAskedAt = 0;
let _namesLocalDone = false;    // this phone's old names dealt with

function _namesOf(cam) {
    return camNames[cam] || (camNames[cam] = {name: '', slots: new Array(NAMES_SLOTS).fill('')});
}
function loadLabel(cam, slot) { const c = camNames[cam]; return (c && c.slots[slot]) || ''; }
function camName(cam) {
    const c = camNames[cam];
    return (c && c.name) || (cam ? 'CAM ' + cam : 'No camera');
}
function saveLabel(cam, slot, label) { setName(cam, slot, label); }
function clearLabel(cam, slot)       { setName(cam, slot, ''); }

// Change a name.  Shown here at once, as the hub will keep it, and sent; the
// hub's answer to every device confirms it.  A position called by its own
// number is no name at all.
function setName(cam, slot, name) {
    let text = new TextDecoder().decode(Uint8Array.from(fitName(name)));
    if (slot !== NAME_SLOT_CAMERA && text === String(slot + 1)) text = '';
    const c = _namesOf(cam);
    if (slot === NAME_SLOT_CAMERA) c.name = text; else c.slots[slot] = text;
    nameSetPayloads([[cam, slot, text]])
        .forEach(p => wsSend(buildPkt(HUB_SENTINEL, CMD_NAME_SET, p)));
    namesChanged();
}
function askNames(cams) {
    if (!cams.length) return;
    cams.forEach(c => _namesWant.add(c));
    _namesAskedAt = Date.now();
    wsSend(buildPkt(HUB_SENTINEL, CMD_NAMES_GET, cams));
}
// Config > Mounts names cameras of the other locations as well.
function askMoreNames() {
    const all = [].concat(...locList().map(l => l.cams), mountTable.map((m, i) => macStr(m) ? i + 1 : 0));
    askNames(Array.from(new Set(all)).filter(c => c && !camNames[c] && !_namesWant.has(c)));
}
function renameCamera(cam) {
    const cur = (camNames[cam] && camNames[cam].name) || '';
    const v = prompt('Name for camera ' + cam + ' (clear it to go back to "CAM ' + cam + '"):', cur);
    if (v !== null) setName(cam, NAME_SLOT_CAMERA, v);
}

// This phone's names from before the hub kept them: sent to the hub once if
// it has none, and removed from the phone either way, so an old name can never
// come back over one set since on another device.
function _takeLocalNames() {
    const out = [];
    try {
        for (let i = localStorage.length - 1; i >= 0; i--) {
            const k = localStorage.key(i), m = /^cm_c(\d+)_s(\d+)_lbl$/.exec(k || '');
            if (!m) continue;
            const v = localStorage.getItem(k) || '';
            localStorage.removeItem(k);
            if (!v || /^Subject \d+$/.test(v) || /^P\d+$/.test(v)) continue;   // old defaults
            out.push([parseInt(m[1], 10), parseInt(m[2], 10), v]);
        }
    } catch (e) {}
    return out;
}

// Only if it is something new: a tap on a button that is being replaced is lost.
function setHtml(el, h) {
    if (el._html === h) return false;
    el.innerHTML = el._html = h;
    return true;
}
function escHtml(s) {
    return String(s).replace(/[&<>"']/g, ch =>
        ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[ch]);
}

// Redraw every place a name shows.
function namesChanged() {
    refreshCamBtnLabels();
    for (const i of shownCams())
        ['ext-pos-cam-lbl-', 'camc-nm-', 'ext-cfg-nm-'].forEach(p => {
            const el = document.getElementById(p + i);
            if (el) el.textContent = camName(i);
        });
    const pick = document.getElementById('camc-pick');
    if (pick) pick.querySelectorAll('button').forEach(b => {
        b.textContent = camName(parseInt(b.dataset.cam, 10));
    });
    refreshPosGrid();
    if (_extActive) {
        if (_extPage === 'positions') refreshExtPositions();
        else if (mountsShown()) { refreshMounts(); refreshLocBox(); }
    }
    if (camPanelShown() && _camMode === 'adv') advRefreshLink();
}

// ============================================================
//  Flash timer (500 ms — drives moving-to border)
// ============================================================
let _flashOn = false;
setInterval(() => {
    _flashOn = !_flashOn;
    // Repaint if any mount has an active target or a moving look-at arrow.
    let any = false;
    for (const i of shownCams()) {
        const la = camSt[i].laArrow;
        if (camSt[i].targetSlot >= 0 || la === 'left' || la === 'right') { any = true; break; }
    }
    if (any) {
        if (_extActive) refreshExtAll();
        else {
            const la = camSt[selCam].laArrow;
            if (camSt[selCam].targetSlot >= 0 || la === 'left' || la === 'right') refreshPosGrid();
        }
    }
    showHome(_homeCam);
}, 500);

// ============================================================
//  WebSocket
// ============================================================
let ws = null;
let _wsRetryTimer = null;

// Number 0 on the wire is every mount there is.  Only the E-STOP is meant for them all;
// selCam is 0 too, where there is no camera.
function _forAll(buf) { return buf[3] === 0 && buf[6] !== CMD_E_STOP; }

function wsSend(buf) {
    if (ws && ws.readyState === WebSocket.OPEN && !_forAll(buf)) ws.send(buf.buffer);
}
// Jog-only variant: drop if send buffer is building up.
// Prevents runaway bufferedAmount that causes the ESP32 to kill the connection,
// while tolerating brief WiFi delays without dropping every packet.
function wsSendJog(buf) {
    if (ws && ws.readyState === WebSocket.OPEN && ws.bufferedAmount < 512 && !_forAll(buf))
        ws.send(buf.buffer);
}

function _wsScheduleRetry() {
    if (_wsRetryTimer !== null) return;   // already pending
    _wsRetryTimer = setTimeout(() => { _wsRetryTimer = null; wsConnect(); }, 2000);
}

function wsConnect() {
    if (_wsRetryTimer !== null) { clearTimeout(_wsRetryTimer); _wsRetryTimer = null; }
    // Don't stack connections — skip if one is already open or mid-handshake
    if (ws && ws.readyState <= WebSocket.OPEN) return;
    try {
        const sock = new WebSocket('ws://' + location.hostname + '/ws');
        ws = sock;
        sock.binaryType = 'arraybuffer';
        // Capture `sock` (not `ws`) in each handler so a stale socket's events
        // never operate on a newer socket that has already replaced `ws`.
        sock.onopen    = () => {
            if (ws !== sock) return;
            setWsSt(true);
            locAsk();
            reqMountTable();
            askNames(shownCams());
        };
        sock.onclose   = () => { if (ws === sock) { setWsSt(false); _wsScheduleRetry(); } };
        sock.onerror   = () => sock.close();   // close THIS socket, not whatever ws points to now
        sock.onmessage = e => onPkt(new Uint8Array(e.data));
    } catch(e) { _wsScheduleRetry(); }
}

// Reconnect immediately when the app returns to foreground.
// Browsers throttle/suspend setTimeout while hidden, so the 2-second retry
// timer may never fire after a screen lock or app switch.
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible')
        if (!ws || ws.readyState >= WebSocket.CLOSING) wsConnect();
});
// iOS Safari bfcache restore / app resume — visibilitychange is unreliable there.
window.addEventListener('pageshow', e => {
    if (e.persisted || !ws || ws.readyState >= WebSocket.CLOSING) wsConnect();
});

function setWsSt(ok) {
    _up = ok;
    ['p-dot','l-dot','gc-dot','ext-ws-dot'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.className = 'ws-dot' + (ok ? ' on' : '');
    });
    if (!ok) {
        onAir = null;
        locs = {};
        _locThere = _locTries = _locSince = 0;
        refreshAir();
        closePlaces();
        refreshLocBox();
    }
    refreshPlace();
}

function onPkt(buf) {
    // The hub may concatenate multiple Teensy packets into one WebSocket frame
    // (e.g. CALIB_PROMPT + STATUS in the same ESP-NOW relay message).
    // Walk the entire buffer so every packet is processed.
    let off = 0;
    while (off + 9 <= buf.length) {
        if (buf[off] !== 0xAA || buf[off + 1] !== 0x55) { off++; continue; }
        const lenF  = buf[off + 2];
        const plen  = lenF - 4;
        if (plen < 0 || off + 9 + plen > buf.length) { off++; continue; }
        const total = 9 + plen;
        const calc  = crc16(buf, off + 2, off + 7 + plen);
        const recv  = (buf[off + 7 + plen] << 8) | buf[off + 8 + plen];
        if (calc !== recv) { off++; continue; }
        _onOnePkt(buf, off);
        off += total;
    }
}

function _onOnePkt(buf, off) {
    const mountId = buf[off + 3];
    const cmd     = buf[off + 6];
    const plen    = buf[off + 2] - 4;

    if (cmd === CMD_STATUS && plen >= 2 && mountId >= 1 && mountId <= NUM_MOUNTS) {
        // STATUS payload (10 bytes):
        //   [0] state  [1] flags  [2] pt_preset  [3] sl_preset
        //   [4..5] slot_occupied_mask  [6..7] slot_at_mask  [8] target_slot  [9] active_la_subject
        const v  = new DataView(buf.buffer, buf.byteOffset + off + 7);
        const cs = camSt[mountId];

        cs.prevState  = cs.state;
        cs.prevFlags  = cs.flags;
        cs.state      = v.getUint8(0);
        cs.flags      = v.getUint8(1);
        const wasConnected = cs.connected;
        cs.connected  = true;
        _stTime[mountId] = Date.now();

        // Clear the locally-selected look-at subject whenever look-at mode toggles.
        const prevLa = !!(cs.prevFlags & FLAG_HAS_SLIDER) && !!(cs.prevFlags & FLAG_LOOK_AT_MODE);
        if (prevLa !== camIsLookAt(mountId)) {
            cs.activeLaSubject = -1;
        }

        if (plen >= 9) {
            const pt = v.getUint8(2);
            const sl = v.getUint8(3);
            if (pt >= 1 && pt <= 4) {
                const was = cs.activePtPreset;
                cs.activePtPreset = pt;
                if (mountId === selCam) setPreset('pt', pt, false);
                // The extended positions page draws a dial per mount from
                // camSt, not just for selCam, so it needs telling too — it is
                // the page whose dials used to move on touch.
                if (was !== pt && _extActive && _extPage === 'positions')
                    refreshExtPositions();
            }
            if (sl >= 1 && sl <= 4) {
                const was = cs.activeSlPreset;
                cs.activeSlPreset = sl;
                if (mountId === selCam) setPreset('sz', sl, false);
                if (was !== sl && _extActive && _extPage === 'positions')
                    refreshExtPositions();
            }
            cs.slotOccupied = v.getUint16(4, false);
            cs.slotAt       = v.getUint16(6, false);
            cs.targetSlot   = v.getUint8(8);
            // Byte [9]: active look-at subject (0-7) or 0xFF = none.
            if (plen >= 10) {
                const subj = v.getUint8(9);
                cs.activeLaSubject = (subj <= 7) ? subj : -1;
            }
            // Byte [10], added by the mount's bridge: the runs the MOUNT has
            // going (STATUS_RUN_*).  Absent = bridge firmware from before
            // mount-owned runs, which this page cannot run positions on.
            cs.runFlags = (plen > STATUS_RUN_BYTE) ? v.getUint8(STATUS_RUN_BYTE) : null;
        } else {
            cs.targetSlot = 0xFF;
        }
        // Heard again after silence: its dials come back on, even from a
        // STATUS too short to carry its speeds.
        if (!wasConnected && mountId === selCam) showSelPresets();

        // If a look-at calibration move just finished, treat it as slider-arrived.
        // The Teensy does not reliably send CP_WAIT_SET_B (sub=4), so we detect
        // the transition from STATE_MOVING_TO_POS in STATUS instead.
        if (camIsLookAt(mountId) &&
                cs.calibPhase === CP_MOVING_TO_B &&
                cs.prevState  === STATE_MOVING_TO_POS &&
                cs.state      !== STATE_MOVING_TO_POS) {
            cs.calibPhase = CP_WAIT_SET_B;
            if (mountId === selCam) {
                hideCalibSheet();
                refreshPosGrid();   // re-arms SET button
                return;
            }
        }

        // Look-at arrow state — driven by target_slot, which the MOUNT sets when
        // a look-at move actually starts and clears when the controller releases
        // the axes (arrival, E-stop or abort alike).
        //
        // This used to follow CMD_LA_MOVE_DIR, injected by the hub as it relayed
        // the command — the hub's intent, not the mount's state — so a press lost
        // on the radio left an arrow flashing for a move that never ran, with
        // nothing able to correct it.  Reading the mount also retires the race
        // window that held 'moving' while waiting for the Teensy to enter
        // LOOK_AT_MOVE: target_slot only appears once it genuinely has.
        if (camIsLookAt(mountId)) {
            // Green comes from the mount, not from "a move just finished here".
            // slot_at bits 8/9 say the slider IS parked at that end, so the
            // arrow clears itself when it leaves — whoever moved it. The latch
            // this replaces could only see moves this page had watched, and its
            // AT_MIN/AT_MAX fallback was unreliable anyway: those flags are set
            // by whichever axis hits a limit and cleared by whichever is checked
            // last, so they say nothing certain about the slider.
            if      (cs.targetSlot === TARGET_SLOT_LA_MIN) cs.laArrow = 'left';
            else if (cs.targetSlot === TARGET_SLOT_LA_MAX) cs.laArrow = 'right';
            else if (cs.slotAt & (1 << SLOT_LA_LEFT_END))  cs.laArrow = 'left-done';
            else if (cs.slotAt & (1 << SLOT_LA_RIGHT_END)) cs.laArrow = 'right-done';
            else                                          cs.laArrow = null;
        }

        if (isShown(mountId)) {
            refreshCamBtns();
            if (mountId === selCam) refreshPosGrid();
            if (_extActive) refreshExtAll();
        }
    }

    // Homing, and where it leaves the limits.  Said for whoever stands beside the camera.
    if (mountId >= 1 && mountId <= NUM_MOUNTS) {
        const v = new DataView(buf.buffer, buf.byteOffset + off + 7, plen);
        const axis = plen ? v.getUint8(0) : 0, known = HOME_AXES.indexOf(axis) >= 0;
        const say = text => {
            if (isShown(mountId))
                toast(camName(mountId) + (axis === AXIS_ZOOM ? ' zoom: ' : ' slider: ') + text);
        };
        if (cmd === CMD_LIMITS_FOUND && plen >= 9 && known) {
            homingLimits(mountId, axis, v.getInt32(1), v.getInt32(5), true);
            if (homed(mountId, axis) === HOME_FAILED) say('no end stop found');
        }
        if (cmd === CMD_HOME_COMPLETE && known) {
            homingComplete(mountId, axis);
            if (homed(mountId, axis) === HOME_YES) say('homed');
            wsSend(mkGetState(mountId));
        }
        if (cmd === CMD_STATE_REPORT && plen === STATE_REPORT_LIMITS_LEN) {
            homingLimits(mountId, AXIS_SLIDER, v.getInt32(6),  v.getInt32(10), false);
            homingLimits(mountId, AXIS_ZOOM,   v.getInt32(14), v.getInt32(18), false);
        }
        if (cmd === CMD_SUBJECT_LIST) {
            let n = 0;
            for (let i = 0; i + SUBJECT_RECORD_LEN <= plen; i += SUBJECT_RECORD_LEN)
                if (v.getUint8(i)) n++;
            camSt[mountId].subjects = n;
        }
        showHome(mountId);
    }

    // The mount's answer to Set Ref.  Nothing on screen moves when a reference
    // is set, so say so.
    if (cmd === CMD_REF_CONFIRMED && plen >= 8 && isShown(mountId))
        toast(camName(mountId) + ': reference set');

    // A refusal.  NO_REF is the one with something to do about it: a look-at
    // calibration or move needs Set Ref 0/0 after every reboot or flash, and
    // refused in silence it looked like a button that did nothing (2026-10-15).
    if (cmd === CMD_NACK && plen >= 3 && isShown(mountId) && buf[off + 9] === NACK_NO_REF)
        toast(camName(mountId) + ': Set Ref 0/0 first — a reboot or flash clears it');

    if (cmd === CMD_LOOK_AT_STATUS && plen >= 13 && mountId >= 1 && mountId <= NUM_MOUNTS) {
        // payload[12] = active subject_id (0-7, or 0xFF = none/deselected)
        const subjId = buf[off + 7 + 12];
        const newActive = (subjId <= 7) ? subjId : -1;
        if (newActive !== camSt[mountId].activeLaSubject) {
            camSt[mountId].activeLaSubject = newActive;
            if (mountId === selCam) refreshPosGrid();
            if (_extActive) refreshExtAll();
        }
    }

    if (cmd === CMD_CALIB_PROMPT && plen >= 1 && mountId >= 1 && mountId <= NUM_MOUNTS) {
        const phase = buf[off + 7];
        // A mount that takes a third aim asks for it as for the second (SOLVED has
        // something else behind the phase).
        const third = phase !== CP_SOLVED && plen >= CALIB_PROMPT_PAYLOAD_LEN
                          && buf[off + 8] === CALIB_AIM_THIRD;
        camSt[mountId].calibPhase = phase;
        if (mountId === selCam) {
            if (phase === CP_MOVING_TO_A || phase === CP_MOVING_TO_B) {
                // Show "moving" overlay — Cancel only, no Set button
                updateCalibSheet(phase, third, third && buf[off + 9] === CALIB_AT_AN_END);
                document.getElementById('calib-sheet').classList.add('show');
                refreshPosGrid();   // SET is not armed on the way to the third aim
                if (_extActive && _extPage === 'positions') refreshExtPositions();
            } else if (phase === CP_WAIT_SET_A) {
                // User was already aimed at the subject when they tapped the slot —
                // confirm point A automatically, no user action required.
                wsSend(mkAddSubjectSetA(selCam));
            } else if (phase === CP_WAIT_SET_B) {
                // Slider reached the far end — dismiss overlay so the user can use
                // the joystick to re-aim.  SET button re-arms to confirm point B.
                hideCalibSheet();
                if (third) toast('Aim at the same spot once more, then SET');
                refreshPosGrid();   // re-arms portrait SET button via calibPhase check
                // Extended Home page: re-arm SET button for point-B confirmation
                if (_extActive && _extPage === 'positions') refreshExtPositions();
            } else if (phase === CP_SOLVED) {
                const solvedSlot = camSt[mountId].calibSubjectId;
                camSt[mountId].calibSubjectId = -1;
                camSt[mountId].calibPhase = 0;
                _extLaSetMode = false; _extSetMode = false;
                // Done without the third aim, from another screen: on its way there
                // the overlay is still up.
                hideCalibSheet();
                if (plen > 10 && (buf[off + 17] & SUBJECT_MISS_THIRD_UNFIT))
                    toast('Saved from two aims: the third was not on the same spot');
                // Auto-select the newly added subject so it shows a green border
                if (solvedSlot >= 0) camSt[mountId].activeLaSubject = solvedSlot;
                refreshPosGrid();
                if (_extActive && _extPage === 'positions') refreshExtPositions();
            } else if (phase === CP_ERROR) {
                camSt[mountId].calibPhase = 0;
                _extLaSetMode = false; _extSetMode = false;
                hideCalibSheet();
                refreshPosGrid();
                if (_extActive && _extPage === 'positions') refreshExtPositions();
            }
        }
    }

    if (cmd === CMD_CONFIG_REPORT && plen >= 1 && mountId >= 1 && mountId <= NUM_MOUNTS) {
        const cs   = camSt[mountId];
        const base = off + 7;   // payload byte 0 in the raw buffer
        cs.oriByte = buf[base]; // orientation flags always present
        if (plen >= 73) {       // full report includes 4×PT + 4×SL + 1×ZM presets (72 speed bytes)
            function _r32(o) { return ((buf[base+o]<<24)|(buf[base+o+1]<<16)|(buf[base+o+2]<<8)|buf[base+o+3])>>>0; }
            cs.ptPresets = [];
            for (let p = 0; p < 4; p++) { const o=1+p*8; cs.ptPresets.push({spd:_r32(o),   acc:_r32(o+4)}); }
            cs.slPresets = [];
            for (let p = 0; p < 4; p++) { const o=33+p*8; cs.slPresets.push({spd:_r32(o),  acc:_r32(o+4)}); }
            cs.zmPreset = { spd: _r32(65), acc: _r32(69) };
        }
        if (plen >= 75) {       // stall thresholds: slider at byte 73, zoom at byte 74
            cs.slThresh = buf[base + 73];
            cs.zmThresh = buf[base + 74];
        }
        if (plen >= 77) {       // rail inclination, int16 tenths of a degree
            let t = (buf[base + 75] << 8) | buf[base + 76];
            if (t & 0x8000) t -= 0x10000;          // sign-extend
            cs.sliderTilt = t / 10;
        }
        if (_extActive && _extPage === 'config') refreshExtConfig();
    }

    if (cmd === CMD_MOUNT_ROUTE && plen >= 5) {
        const base = off + 7;           // a hub from before camera 6 sends five
        mountRoute = Array.from(buf.subarray(base, base + Math.min(plen, NUM_MOUNTS)));
        if (mountsShown()) refreshMounts();
    }

    if (cmd === CMD_SAT_NAMES && plen >= SAT_SLOTS * SAT_NAME_LEN) {
        // Same layout the PC app decodes: fixed-width NUL-padded slots, slot i
        // reported as i+1 to match what CMD_MOUNT_ROUTE puts in mountRoute.
        const base = off + 7;
        satNames = {};
        for (let i = 0; i < SAT_SLOTS; i++) {
            const raw = buf.subarray(base + i * SAT_NAME_LEN,
                                     base + (i + 1) * SAT_NAME_LEN);
            let end = raw.indexOf(0);
            if (end < 0) end = raw.length;
            const name = new TextDecoder().decode(raw.subarray(0, end)).trim();
            if (name) satNames[i + 1] = name;
        }
        if (mountsShown()) refreshMounts();
    }

    if (cmd === CMD_MOUNT_TABLE && plen >= 30) {
        const base = off + 7;
        mountTable = [];
        for (let i = 0; i < NUM_MOUNTS && (i + 1) * 6 <= plen; i++)
            mountTable.push(Array.from(buf.subarray(base + i * 6, base + i * 6 + 6)));
        if (mountsShown()) { refreshMounts(); askMoreNames(); }
    }

    if (cmd === CMD_ON_AIR && plen >= 9) {
        const v = new DataView(buf.buffer, buf.byteOffset + off + 7);
        onAir = {who: v.getUint8(0), pgm: v.getUint32(1), pvw: v.getUint32(5), at: Date.now()};
        refreshAir();
    }

    if (cmd === CMD_LOCATION) {
        const l = locParse(buf.subarray(off + 7, off + 7 + plen));
        if (l) locHeard(l);
    }

    if (cmd === CMD_PAIR_CONFLICT && plen >= 13) {
        const base = off + 7, cam = buf[base];
        pairConflict = (cam >= 1 && cam <= NUM_MOUNTS) ? {
            cam:    cam,
            newMac: Array.from(buf.subarray(base + 1, base + 7)),
            oldMac: Array.from(buf.subarray(base + 7, base + 13)),
        } : null;                       // cam 0 = dismiss
        renderConflict();
    }

    // A mount's own health: its camera link, from the flags at byte 19 — the
    // same bits, read the same way, as the PC app.  The hub sends each mount's
    // every 10 s, and the latest ones straight away when this page connects.
    if (cmd === CMD_HEALTH && plen >= 24 && mountId >= 1 && mountId <= NUM_MOUNTS
            && buf[off + 7] === HEALTH_NODE_BRIDGE) {
        const f = buf[off + 7 + 19], c = camCtl[mountId], was = c.link;
        c.link = !(f & HEALTH_FLAG_BLE_BUILD)   ? null
               : (f & HEALTH_FLAG_CAM_UNPAIRED) ? 'unpaired'
               : !!(f & HEALTH_FLAG_BLE_LINK);
        if (c.link !== was) camChanged(mountId);
    }

    // The camera's own report of a setting, relayed verbatim — including a
    // change made on the camera body, which is the point of showing it.
    if (cmd === CMD_CAM_STATUS && plen >= 8 && mountId >= 1 && mountId <= NUM_MOUNTS) {
        const upd = decodeCamStatus(buf.subarray(off + 7, off + 7 + plen));
        const c = camCtl[mountId], now = performance.now();
        let any = false;
        for (const k in upd) { c.heard[k] = upd[k]; c.heardAt[k] = now; any = true; }
        if (any) camChanged(mountId);
    }

    // One camera's names, whole — the hub's answer to a request, or its word
    // that some device changed one.
    if (cmd === CMD_NAMES && plen >= 2) {
        const r = parseNames(buf.subarray(off + 7, off + 7 + plen));
        if (r && r.cam >= 1) {
            const c = _namesOf(r.cam);
            c.name = r.name;
            for (let s = 0; s < NAMES_SLOTS; s++) c.slots[s] = r.slots[s] || '';
            _namesWant.delete(r.cam);
            if (isShown(r.cam) || mountsShown()) namesChanged();
        }
    }

    // The hub's rev: it moves whenever any name does, so a phone that missed a
    // change — a full WebSocket queue drops frames — sees it move and asks.
    if (cmd === CMD_NAMES_REV && plen >= 8) {
        const info = parseNamesRev(buf.subarray(off + 7, off + 7 + plen));
        if (info && !_namesLocalDone) {
            _namesLocalDone = true;
            const local = _takeLocalNames();
            if (local.length && info.named === 0) {
                nameSetPayloads(local)
                    .forEach(p => wsSend(buildPkt(HUB_SENTINEL, CMD_NAME_SET, p)));
            }
        }
        // Moved: ask for everything shown, even with an answer outstanding —
        // waiting on that one would miss a change to a different camera.
        if (info && info.rev !== _namesRev) {
            _namesRev = info.rev;
            askNames(shownCams());
        }
    }
}

// A name asked for and not heard within 4 s went missing on the way: ask again.
setInterval(() => {
    if (_namesWant.size && Date.now() - _namesAskedAt > 4000
            && ws && ws.readyState === WebSocket.OPEN)
        askNames(Array.from(_namesWant));
}, 1000);

// Disconnect detection — no STATUS for MOUNT_PRESENCE_TIMEOUT_MS
function checkPresence() {
    const now = Date.now();
    let changed = false, selChanged = false;
    for (let i = 1; i <= NUM_MOUNTS; i++) {
        const was = camSt[i].connected;
        camSt[i].connected = !!_stTime[i] &&
                             (now - _stTime[i] < MOUNT_PRESENCE_TIMEOUT_MS);
        if (was !== camSt[i].connected) {
            camSt[i].targetSlot = 0xFF;
            if (!camSt[i].connected) {
                camSt[i].oriByte    = null;   // stale config on disconnect
                camSt[i].ptPresets  = null;
                camSt[i].slPresets  = null;
                camSt[i].zmPreset   = null;
                camSt[i].slThresh   = null;
                camSt[i].zmThresh   = null;
                camSt[i].homing     = makeHoming();
                if (i === _homeCam) closeHome();
            }
            changed = true;
            if (i === selCam) selChanged = true;
        }
        homingOver(i, now);
    }
    if (changed) refreshCamBtns();
    if (selChanged) showSelPresets();   // its dials go off, or come back on
    if (changed && _extActive) refreshExtAll();
}
setInterval(checkPresence, 500);

// ============================================================
//  Cam buttons  (shared between views; built again for other cameras)
// ============================================================
const CAM_BARS = ['p-cam-bar', 'l-cam-bar', 'gc-cam-bar', 'ext-pos-cam-bar'];

// Where the cameras would be, at a location without any.
function noCams(box) {
    if (!shownCams().length)
        box.innerHTML = '<div class="cam-none">No cameras here yet. They are chosen '
            + (document.getElementById('ext-view').contains(box) ? '' : 'in the Extended view, ')
            + 'under Config, Mounts.</div>';
}

function makeCamBtns(containerId) {
    const bar = document.getElementById(containerId);
    bar.innerHTML = '';
    noCams(bar);
    for (const i of shownCams()) {
        const btn = document.createElement('button');
        btn.className = 'cam-btn';
        btn.dataset.cam = btn.dataset.air = i;
        btn.innerHTML = `<span class="cam-nm"></span><span class="dot" id="${containerId}-dot${i}"></span>`;
        btn.querySelector('.cam-nm').textContent = camBtnLabel(i);   // text, never markup
        const does = () => camBtnDoes(containerId, i);
        holdForHome(btn, i, () => does() === 'select');
        btn.addEventListener('click', () => {
            if (btn._held) { btn._held = false; return; }     // it was held, and that was that
            // Positions cam bar: CLEAR armed → clear all 10 slots for this camera
            if (does() === 'clear') {
                const cs = camSt[i];
                if (cs.connected) {
                    for (let s = 0; s < NUM_SLOTS; s++) {
                        if (cs.slotOccupied & (1 << s)) wsSend(mkClearPos(i, s));
                    }
                }
                if (_extActive && _extPage === 'positions') refreshExtPositions();
                return;
            }
            // EDIT armed: rename the camera, as the PC app does — for every
            // device, since the name is the hub's.
            if (does() === 'rename') { renameCamera(i); return; }
            // Run armed, or this camera running: start or stop its run, as the
            // PC app's camera buttons do — a running camera's button stops it
            // even with Run disarmed, rather than selecting it.
            if (does() === 'run') { toggleRun(i); return; }
            selectCam(i);
        });
        bar.appendChild(btn);
    }
}

// What a press on a camera's button does just now.
function camBtnDoes(containerId, i) {
    return containerId === 'ext-pos-cam-bar' && _extClearMode ? 'clear'
         : uiMode === 'edit'            ? 'rename'
         : _runMode || camRunning(i)    ? 'run' : 'select';
}

function selectCam(i) {
    selCam = i;
    document.documentElement.style.setProperty('--cam-color', camAccent(i));
    document.documentElement.style.setProperty('--cam-bg', camBg(i));
    refreshCamBtns();
    refreshPosGrid();
    showSelPresets();
    if (arcPT) arcPT.setColor(camAccent(i));
    if (arcSZ) arcSZ.setColor(camAccent(i));
    if (_extActive && _extPage === 'positions') refreshExtPositions();
}

function refreshCamBtns() {
    document.querySelectorAll('.cam-btn').forEach(btn => {
        const id = parseInt(btn.dataset.cam);
        btn.classList.toggle('sel', id === selCam);
    });
    CAM_BARS.forEach(barId => {
        for (const i of shownCams()) {
            const dot = document.getElementById(`${barId}-dot${i}`);
            if (dot) dot.className = 'dot' + (camSt[i].connected ? ' on' : '');
        }
    });
    // A focus button follows the selected camera and whether its mount is up.
    refreshFocusBtns();
    refreshCamBtnLabels();
    refreshAir();
}

// What a camera button says: its name — or, as on the PC app, "■ STOP" while
// that camera is running and "▶ RUN" for the others while Run is armed.
function camBtnLabel(i) {
    if (camRunning(i)) return '■ STOP';
    if (_runMode)      return '▶ RUN';
    return camName(i);
}
function refreshCamBtnLabels() {
    document.querySelectorAll('.cam-btn').forEach(btn => {
        const i = parseInt(btn.dataset.cam, 10), nm = btn.querySelector('.cam-nm');
        if (nm) nm.textContent = camBtnLabel(i);
        btn.classList.toggle('running', camRunning(i));
    });
    if (_moveOpen) moveTitle();     // a rename, or another camera picked under it
}

// ============================================================
//  Portrait — position grid
// ============================================================
function buildPosGrid() {
    // Portrait grid and the game-controller grid share the same slot buttons and
    // click handler; refreshPosGrid() paints both from the selected camera's state.
    ['p-pos-grid', 'gc-pos-grid'].forEach(gridId => {
        const grid = document.getElementById(gridId);
        if (!grid) return;
        grid.innerHTML = '';
        for (let s = 0; s < NUM_SLOTS; s++) {
            const btn = document.createElement('button');
            btn.className = 'pos-btn';
            btn.dataset.slot = s;
            btn.addEventListener('click', () => onPosClick(s));
            grid.appendChild(btn);
        }
        // The GC grid is the PC app's camera row — ten positions in a line — so
        // its focus button goes where the PC app's does, after the tenth.
        if (gridId === 'gc-pos-grid') {
            const fb = document.createElement('button');
            fb.className = 'focus-btn';
            fb.id = 'gc-focus';
            fb.dataset.cam = 'sel';
            wireFocusBtn(fb);
            grid.appendChild(fb);
        }
    });
}

function refreshPosGrid() {
    const cs = camSt[selCam];
    const la = camIsLookAt(selCam);

    // SET button: armed in set-mode, or when waiting for the user to confirm
    // look-at point B (slider has arrived; user re-aims then presses SET).
    const waitingSetB = la && cs.calibPhase === CP_WAIT_SET_B;
    const setArmed = uiMode === 'set' || waitingSetB;
    document.getElementById('btn-set').classList.toggle('armed', setArmed);
    const gcSetBtn = document.getElementById('gc-set');
    if (gcSetBtn) gcSetBtn.classList.toggle('armed', setArmed);

    ['p-pos-grid', 'gc-pos-grid'].forEach(gridId => {
    for (let s = 0; s < NUM_SLOTS; s++) {
        const btn = document.querySelector(`#${gridId} [data-slot="${s}"]`);
        if (!btn) continue;

        if (la) {
            if (s >= 8) {
                // Arrow buttons — border reflects look-at move direction state.
                btn.textContent = s === 8 ? '◀' : '▶';
                const dir = s === 8 ? 'left' : 'right';
                const arr = cs.laArrow;
                let cls = 'pos-btn la-arrow';
                if (arr === dir)             cls += ' la-moving' + (_flashOn ? '' : ' flash-off');
                else if (arr === dir+'-done') cls += ' la-done';
                btn.className = cls;
            } else {
                // Subject buttons 1-8
                const stored = !!(cs.slotOccupied & (1 << s));
                const active = (s === cs.activeLaSubject);
                const lbl = loadLabel(selCam, s);
                btn.textContent = lbl || `${s + 1}`;
                btn.className = 'pos-btn la-subject'
                    + (stored ? ' la-stored' : '')
                    + (active ? ' la-active' : '')
                    + (uiMode === 'edit' ? ' edit-mode' : '');
            }
        } else {
            const occupied  = !!(cs.slotOccupied & (1 << s));
            const atPos     = !!(cs.slotAt       & (1 << s));
            const isTarget  = (cs.targetSlot !== 0xFF && cs.targetSlot === s);
            const lbl       = loadLabel(selCam, s);

            // A name shows while the position holds a shot, as on the PC app.
            btn.textContent = (occupied && lbl) || `${s + 1}`;

            let cls = 'pos-btn';
            if (isTarget) {
                cls += ' moving-to';
                if (!_flashOn) cls += ' flash-off';
            } else if (occupied && atPos) {
                cls += ' stored at-pos';
            } else if (occupied) {
                cls += ' stored';
            }
            if (uiMode === 'edit') cls += ' edit-mode';
            btn.className = cls;
        }
    }
    });
}

function onPosClick(slot) {
    const cs = camSt[selCam];

    if (camIsLookAt(selCam)) {
        if (!cs.connected) return;
        if (slot >= 8) {
            // Arrow buttons — a look-at move or a slide to that end
            laArrow(selCam, (slot === 8) ? 0 : 1);   // 0=left/min, 1=right/max
        } else {
            if (uiMode === 'set') {
                if (!cs.connected) { alert('Camera not connected'); return; }
                cs.calibSubjectId = slot;
                wsSend(mkAddSubjectStart(selCam, slot, ''));
                setUiMode('move');
            } else if (uiMode === 'clear') {
                if (!(cs.slotOccupied & (1 << slot))) return;
                if (cs.activeLaSubject === slot) cs.activeLaSubject = -1;
                cs.slotOccupied &= ~(1 << slot);
                wsSend(mkClearPos(selCam, slot));
                refreshPosGrid();
            } else if (uiMode === 'edit') {
                const occupied = !!(cs.slotOccupied & (1 << slot));
                if (!occupied) return;
                const cur = loadLabel(selCam, slot) || String(slot + 1);
                const lbl = prompt('Subject name (clear to delete):', cur);
                if (lbl === null) return;
                if (lbl.trim() === '') {
                    clearLabel(selCam, slot);
                    wsSend(mkClearPos(selCam, slot));
                } else {
                    saveLabel(selCam, slot, lbl.trim());
                }
                refreshPosGrid();
            } else {
                // Move mode — toggle local selection and send switch command
                if (cs.activeLaSubject === slot) {
                    cs.activeLaSubject = -1;
                } else {
                    cs.activeLaSubject = slot;
                    wsSend(mkSwitchSubject(selCam, slot));
                }
                refreshPosGrid();
            }
        }
        return;
    }

    if (uiMode === 'set') {
        if (!cs.connected) { alert('Camera not connected'); return; }
        // Store current mount position — mount sends back updated STATUS immediately
        wsSend(mkStorePos(selCam, slot));
        setUiMode('move');

    } else if (uiMode === 'clear') {
        if (!(cs.slotOccupied & (1 << slot))) return;
        if (cs.slotAt & (1 << slot)) cs.slotAt &= ~(1 << slot);
        cs.slotOccupied &= ~(1 << slot);
        wsSend(mkClearPos(selCam, slot));
        refreshPosGrid();

    } else if (uiMode === 'edit') {
        const occupied = !!(cs.slotOccupied & (1 << slot));
        if (!occupied) return;
        // The slot's own number as the starting text, not "P3": the name is
        // shared now, and an OK pressed on a made-up default would give every
        // device a name nobody chose.
        const cur = loadLabel(selCam, slot) || String(slot + 1);
        const lbl = prompt('Position name (clear to delete):', cur);
        if (lbl === null) return;
        if (lbl.trim() === '') {
            clearLabel(selCam, slot);
            wsSend(mkClearPos(selCam, slot));
        } else {
            saveLabel(selCam, slot, lbl.trim());
        }
        refreshPosGrid();

    } else {
        // Move mode — recall by slot index; mount uses its own stored coordinates.
        // targetSlot will be set by the next STATUS packet from the Teensy,
        // which arrives on all connected clients simultaneously.
        const occupied = !!(cs.slotOccupied & (1 << slot));
        if (!occupied) return;
        if (!cs.connected) { alert('Camera not connected'); return; }
        wsSend(mkGotoSlot(selCam, slot));
    }
}

function setUiMode(m) {
    uiMode = m;
    // SET, EDIT and CLEAR each give a camera button another meaning; Run is
    // one more, so arming any of them disarms it — as on the PC app.
    if (m !== 'move' && _runMode) setRunMode(false);
    document.getElementById('btn-edit').classList.toggle('armed', m === 'edit');
    const editBtnExt = document.getElementById('btn-edit-ext');
    if (editBtnExt) editBtnExt.classList.toggle('armed', m === 'edit');
    const clearBtn = document.getElementById('btn-clear-p');
    if (clearBtn) clearBtn.classList.toggle('clear-armed', m === 'clear');
    const gcClearBtn = document.getElementById('gc-clear');
    if (gcClearBtn) gcClearBtn.classList.toggle('clear-armed', m === 'clear');
    refreshPosGrid();   // refreshPosGrid manages btn-set / gc-set armed state
    if (_extActive && _extPage === 'positions') refreshExtPositions();
}

// SET click — shared by the portrait and game-controller SET buttons: confirm
// look-at point B when we're waiting for it, otherwise toggle set-mode.
function doSetClick() {
    const cs = camSt[selCam];
    if (camIsLookAt(selCam) && cs.calibPhase === CP_WAIT_SET_B) {
        wsSend(mkAddSubjectSetB(selCam));
    } else {
        setUiMode(uiMode === 'set' ? 'move' : 'set');
    }
}

function updateCalibSheet(phase, third, atEnd) {
    const titleEl = document.getElementById('calib-title');
    const detEl   = document.getElementById('calib-detail');
    // From the third aim on the subject is stored, and there is nothing to cancel.
    document.getElementById('calib-cancel-btn').textContent = third ? 'Skip' : 'Cancel';
    if (third) {
        titleEl.textContent = 'Subject saved — one more aim';
        detEl.textContent   = 'Wait for the slider to reach ' + (atEnd ? 'the other end' : 'the middle') +
            '. A third aim keeps the camera on it between the ends too. Skip leaves it as it is.';
    } else if (phase === CP_MOVING_TO_A || phase === CP_MOVING_TO_B) {
        titleEl.textContent = 'Moving slider…';
        detEl.textContent   = 'Wait for the slider to reach the other end.';
    } else if (phase === CP_ERROR) {
        titleEl.textContent = '✗ Failed';
        detEl.textContent   = 'Calibration failed. Check slider range and try again.';
    }
}

function hideCalibSheet() {
    document.getElementById('calib-sheet').classList.remove('show');
}

// ============================================================
//  Speed Dial  (portrait — arc matches hub display; tap to cycle preset 1→4)
// ============================================================
let dialPT = null, dialSZ = null;
let gcDialPT = null, gcDialSZ = null;

class SpeedDial {
    // Arc geometry mirrors the LVGL hub-display dial:
    //   300° sweep, start at 120° CW from right (≈ 8 o'clock)
    //   4 dots at the exact arc positions for each preset level
    //   indicator fills (preset-1)/3 of the sweep; dot[i] lights when i < preset
    constructor(canvasId, which) {
        this.cv     = document.getElementById(canvasId);
        this.ctx    = this.cv.getContext('2d');
        this.which  = which;   // 'pt' or 'sz'
        this.preset = 0;       // off until a connected mount reports its speed
        // Crisp rendering on high-DPI screens
        const dpr = window.devicePixelRatio || 1;
        const css = 90;
        this._css = css;
        this.cv.style.width  = css + 'px';
        this.cv.style.height = css + 'px';
        this.cv.width  = css * dpr;
        this.cv.height = css * dpr;
        this.ctx.scale(dpr, dpr);
        // Tap / click cycles the preset for this group
        this.cv.addEventListener('click', () => {
            if (!presetDialLive(this.which)) return;   // off
            setPreset(this.which, (this.preset % 4) + 1, true);
        });
        this.draw();
    }

    update(n) {
        this.preset = Math.max(0, Math.min(4, n));   // 0 = off: no mount, or no slider
        this.draw();
    }

    draw() {
        const c  = this.ctx;
        const sz = this._css;
        const cx = sz / 2, cy = sz / 2;
        const R  = sz * 0.32;   // arc track radius — pulled inward to leave room for dots
        const Rd = sz * 0.38;   // dot ring radius — sits outside the arc track
        const tw = sz * 0.09;   // background track width
        const iw = sz * 0.10;   // indicator width
        const dr = sz * 0.028;  // dot radius
        const n  = this.preset;
        const N  = 5;           // 5 dots → 4 segments → 4 speed levels
        const dormant = (n <= 0);                    // off: no mount, or no slider
        const lit = dormant ? '#3a3a3a' : '#00aeef';

        const startA = (120 * Math.PI) / 180;   // 8-o'clock
        const sweepA = (300 * Math.PI) / 180;   // 300° clockwise to 2-o'clock
        // Fill covers n out of 4 segments (dot 0 → dot n)
        const fillA  = startA + (n / 4) * sweepA;

        c.clearRect(0, 0, sz, sz);

        // Background track
        c.beginPath();
        c.arc(cx, cy, R, startA, startA + sweepA);
        c.strokeStyle = '#1a1a1a';
        c.lineWidth   = tw;
        c.lineCap     = 'round';
        c.stroke();

        // Filled indicator — covers segments 0 through n-1 (none when dormant)
        if (!dormant) {
            c.beginPath();
            c.arc(cx, cy, R, startA, fillA);
            c.strokeStyle = lit;
            c.lineWidth   = iw;
            c.lineCap     = 'round';
            c.stroke();
        }

        // 5 dots on a wider ring (Rd) — sit outside the arc track; dot i lit when i <= n
        for (let i = 0; i < N; i++) {
            const a  = startA + (i / (N - 1)) * sweepA;
            const dx = cx + Rd * Math.cos(a);
            const dy = cy + Rd * Math.sin(a);
            c.beginPath();
            c.arc(dx, dy, dr, 0, Math.PI * 2);
            c.fillStyle = (!dormant && i <= n) ? lit : '#252525';
            c.fill();
        }

        // Centre number — a dash when off
        c.fillStyle      = dormant ? '#555' : lit;
        c.font           = `bold ${Math.round(sz * 0.34)}px system-ui,sans-serif`;
        c.textAlign      = 'center';
        c.textBaseline   = 'middle';
        c.fillText(dormant ? '–' : n, cx, cy);
    }
}

// ============================================================
//  ArcPreset  (landscape — arc speed indicator, style matching the AMOLED)
//   mirror=false → left panel (SZ): dots/fill grow left→right
//   mirror=true  → right panel (PT): dots/fill grow right→left
// ============================================================
class ArcPreset {
    constructor(canvasId, which, mirror) {
        this.cv     = document.getElementById(canvasId);
        this.ctx    = this.cv.getContext('2d');
        this.which  = which;
        this.mirror = mirror;
        this.preset = 0;       // off until a connected mount reports its speed
        this.color  = camAccent(selCam);
        this._dpr   = window.devicePixelRatio || 1;
        this._w = 0; this._h = 0;
        this._R = 0; this._cx = 0; this._cy = 0;
        // Tap cycles the preset (same as portrait SpeedDial)
        this.cv.addEventListener('click', () => {
            if (!presetDialLive(this.which)) return;   // off
            setPreset(this.which, (this.preset % 4) + 1, true);
        });
    }

    resize(w) {
        const HALF   = 20 * Math.PI / 180;  // ±20° = 40° total sweep
        const DOT_R  = 10;          // must match draw()
        const LINE_W = 12;          // must match draw()
        // Horizontal padding so dots + stroke don't bleed off the canvas edges
        const H_PAD  = DOT_R + Math.ceil(LINE_W / 2);  // 16 px each side
        // Top padding must fit the arc-apex dot (which sits at y = TOP_PAD)
        const TOP_PAD= DOT_R + 3;   // 13 px
        const BOT_PAD= 4;
        const dpr    = this._dpr;
        // Shrink the arc chord by H_PAD on each side so endpoints sit inside canvas
        const arc_w  = Math.max(20, w - 2 * H_PAD);
        const R      = (arc_w / 2) / Math.sin(HALF);
        const sagitta= R * (1 - Math.cos(HALF));
        const h      = Math.ceil(TOP_PAD + sagitta + DOT_R + BOT_PAD);
        this._w = w; this._h = h; this._R = R;
        this._cx = w / 2;           // centred on full canvas width
        // Circle centre is below the canvas so the arc arches upward
        this._cy = TOP_PAD + R;
        const cw = Math.round(w * dpr);
        const ch = Math.round(h * dpr);
        if (this.cv.width !== cw || this.cv.height !== ch) {
            this.cv.width  = cw; this.cv.height = ch;
            this.cv.style.width  = w + 'px';
            this.cv.style.height = h + 'px';
            this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }
        this.draw();
    }

    update(n) { this.preset = Math.max(0, Math.min(4, n)); this.draw(); }   // 0 = off
    setColor(hex) { this.color = hex; this.draw(); }

    draw() {
        if (!this._w) return;
        const c  = this.ctx;
        const w  = this._w, h = this._h;
        const cx = this._cx, cy = this._cy, R = this._R;
        const n  = this.preset;
        const col = this.color;
        const dim = '#262626';
        c.clearRect(0, 0, w, h);

        // Arc spans 250°→290° (±20° around 270° = the "top" of the circle below).
        // Clockwise through 270° produces the upward arch shape.
        const DEG = Math.PI / 180;
        const A0 = 250 * DEG;   // left end of arc
        const A4 = 290 * DEG;   // right end of arc
        const N  = 5;           // 5 dots → 4 segments → 4 speed levels
        const DOT_R  = 10;
        const LINE_W = 12;

        // Evenly-spaced dot angles along the arc
        const angles = [];
        for (let i = 0; i < N; i++)
            angles.push(A0 + (i / (N - 1)) * (A4 - A0));

        // Dot screen coordinates
        const pts = angles.map(a => ({
            x: cx + R * Math.cos(a),
            y: cy + R * Math.sin(a)
        }));

        // 4 arc segments between consecutive dots
        for (let i = 0; i < 4; i++) {
            // not-mirrored (SZ/left):  segment i lit when i < n  (fills left→right)
            // mirrored     (PT/right): segment i lit when i >= 4-n (fills right→left)
            const lit = this.mirror ? (i >= 4 - n) : (i < n);
            c.beginPath();
            c.arc(cx, cy, R, angles[i], angles[i + 1]);
            c.strokeStyle = lit ? col : dim;
            c.lineWidth   = LINE_W;
            c.lineCap     = 'butt';
            c.stroke();
        }

        // 5 dots on top of the arc segments
        for (let i = 0; i < N; i++) {
            // not-mirrored: dot i lit when i <= n   (leftmost dot always lit at preset≥1)
            // mirrored:     dot i lit when i >= N-1-n (rightmost dot always lit)
            // Off (n = 0) lights nothing, not even that end dot.
            const lit = n > 0 && (this.mirror ? (i >= N - 1 - n) : (i <= n));
            c.beginPath();
            c.arc(pts[i].x, pts[i].y, DOT_R, 0, Math.PI * 2);
            c.fillStyle = lit ? col : dim;
            c.fill();
        }
    }
}

// ============================================================
//  HSlider — 1-axis horizontal drag widget, snaps to centre on release
// ============================================================
// Helper: rounded-rect path (Canvas Level 1 compatible)
function rrPath(c,x,y,w,h,r){
    c.moveTo(x+r,y);c.lineTo(x+w-r,y);c.quadraticCurveTo(x+w,y,x+w,y+r);
    c.lineTo(x+w,y+h-r);c.quadraticCurveTo(x+w,y+h,x+w-r,y+h);
    c.lineTo(x+r,y+h);c.quadraticCurveTo(x,y+h,x,y+h-r);
    c.lineTo(x,y+r);c.quadraticCurveTo(x,y,x+r,y);c.closePath();
}

class HSlider {
    constructor(canvasId, onChange) {
        this.cv  = document.getElementById(canvasId);
        this.ctx = this.cv.getContext('2d');
        this.val = 0;   // normalised [-1, 1]
        this.pid = null;
        this.cb  = onChange;
        this.cv.addEventListener('pointerdown',        e => this._dn(e));
        this.cv.addEventListener('pointermove',        e => this._mv(e));
        this.cv.addEventListener('pointerup',          e => this._up(e));
        this.cv.addEventListener('pointercancel',      e => this._up(e));
        this.cv.addEventListener('lostpointercapture', e => {
            if (e.pointerId !== this.pid) return;
            this.pid = null; this.val = 0; this.cb(0); this.draw();
        });
    }

    resize(w, h) { this.cv.width = w; this.cv.height = h; this.draw(); }

    _tw()  { return Math.round(this.cv.height * 0.82); }   // thumb width ≈ square
    _maxR(){ return (this.cv.width - this._tw()) / 2; }    // max pixel deflection

    _norm(e) {
        const r   = this.cv.getBoundingClientRect();
        const cx  = this.cv.width / 2;
        const dx  = e.clientX - r.left - cx;
        const mx  = this._maxR();
        const raw = mx > 0 ? Math.max(-1, Math.min(1, dx / mx)) : 0;
        // Apply deadzone
        const dead = 0.04;
        if (Math.abs(raw) < dead) return 0;
        return Math.sign(raw) * (Math.abs(raw) - dead) / (1 - dead);
    }

    _dn(e) {
        if (this.pid !== null) return;
        this.pid = e.pointerId;
        this.cv.setPointerCapture(e.pointerId);
        this.val = this._norm(e); this.cb(this.val); this.draw();
        e.preventDefault();
    }
    _mv(e) {
        if (e.pointerId !== this.pid) return;
        this.val = this._norm(e); this.cb(this.val); this.draw();
        e.preventDefault();
    }
    _up(e) {
        if (e.pointerId !== this.pid) return;
        this.pid = null; this.val = 0; this.cb(0); this.draw();
    }

    cancel() {
        if (this.pid === null) return;
        try { this.cv.releasePointerCapture(this.pid); } catch(e) {}
        this.pid = null; this.val = 0; this.cb(0); this.draw();
    }

    get active() { return this.pid !== null; }

    draw() {
        const c = this.ctx;
        const w = this.cv.width, h = this.cv.height;
        const act = this.active;
        const tw = this._tw(), th = tw;
        const mx = this._maxR();
        const cx = w / 2 + this.val * mx;
        const ty = (h - th) / 2;

        c.clearRect(0, 0, w, h);

        // Track
        const tr = h * 0.28;
        c.beginPath(); rrPath(c, 0, (h - tr*2)/2, w, tr*2, tr);
        c.fillStyle = act ? 'rgba(33,150,243,0.12)' : '#1c1c1c'; c.fill();
        c.strokeStyle = act ? '#2196f3' : '#3a3a3a'; c.lineWidth = 1.5; c.stroke();

        // Centre tick
        c.beginPath();
        c.moveTo(w/2, h*0.22); c.lineTo(w/2, h*0.78);
        c.strokeStyle = '#404040'; c.lineWidth = 1; c.stroke();

        // Thumb
        const g = c.createLinearGradient(cx-tw/2, ty, cx+tw/2, ty+th);
        g.addColorStop(0, act ? '#90caf9' : '#5a5a5a');
        g.addColorStop(1, act ? '#1565c0' : '#2e2e2e');
        c.beginPath(); rrPath(c, cx-tw/2, ty, tw, th, 7);
        c.fillStyle = g; c.fill();
        c.strokeStyle = act ? '#64b5f6' : '#555'; c.lineWidth = 1.5; c.stroke();
    }
}

// ============================================================
//  Joystick
// ============================================================
class Joystick {
    constructor(canvasId, onChange) {
        this.cv  = document.getElementById(canvasId);
        this.ctx = this.cv.getContext('2d');
        this.x   = 0;
        this.y   = 0;
        this.pid = null;
        this.cb  = onChange;
        this.cv.addEventListener('pointerdown',      e => this._dn(e));
        this.cv.addEventListener('pointermove',      e => this._mv(e));
        this.cv.addEventListener('pointerup',        e => this._up(e));
        this.cv.addEventListener('pointercancel',    e => this._up(e));
        // Safety net: browser may fire lostpointercapture without a matching
        // pointercancel (e.g. when the canvas is hidden during orientation change).
        // Without this, this.pid stays non-null and all subsequent touches are blocked.
        this.cv.addEventListener('lostpointercapture', e => {
            if (e.pointerId !== this.pid) return;
            this.pid = null; this.x = 0; this.y = 0;
            this.cb(0, 0); this.draw();
        });
    }

    resize(sz) { this.cv.width = sz; this.cv.height = sz; this.draw(); }

    _R()  { return this.cv.width * 0.42; }
    _cxy(){ return [this.cv.width/2, this.cv.height/2]; }

    // Where a touch is, from the stick's centre.
    _off(e) {
        const r = this.cv.getBoundingClientRect(), [cx, cy] = this._cxy();
        return [e.clientX - r.left - cx, e.clientY - r.top - cy];
    }
    // On the stick: inside its ring, the ring's 2 px line included.
    _inRing(e) { const [dx, dy] = this._off(e); return Math.hypot(dx, dy) <= this._R() + 1; }

    _norm(e) {
        const R = this._R();
        let [dx, dy] = this._off(e);
        const d = Math.sqrt(dx*dx + dy*dy);
        if (d > R) { dx = dx/d*R; dy = dy/d*R; }
        // Circular → square mapping: scale so the largest component reaches ±1.0
        // at full deflection in any direction.  At 45° both axes hit 1.0;
        // magnitude is preserved so partial deflection gives proportional speed.
        let x = dx/R, y = dy/R;
        const mag  = Math.sqrt(x*x + y*y);
        const maxC = Math.max(Math.abs(x), Math.abs(y));
        if (maxC > 0) { x = x/maxC*mag; y = y/maxC*mag; }
        return [x, y];
    }

    _dn(e) {
        // A touch must START inside the ring (the operator, 2026-10-01).  The
        // square's corners are empty, and what sits beside them must be safe
        // to miss: E-STOP and EDIT in the portrait stick's corners, the Move
        // popup's focus button.  A touch in a corner reads as full deflection,
        // so a tap that missed one of those could start a full-speed jog.
        // Once started, a drag may go anywhere, held at the ring as before.
        if (this.pid !== null || !this._inRing(e)) return;
        this.pid = e.pointerId;
        this.cv.setPointerCapture(e.pointerId);
        [this.x, this.y] = this._norm(e);
        this.cb(this.x, this.y);
        this.draw();
        e.preventDefault();
    }

    _mv(e) {
        if (e.pointerId !== this.pid) return;
        [this.x, this.y] = this._norm(e);
        this.cb(this.x, this.y);
        this.draw();
        e.preventDefault();
    }

    _up(e) {
        if (e.pointerId !== this.pid) return;
        this.pid = null;
        this.x = 0; this.y = 0;
        this.cb(0, 0);
        this.draw();
    }

    // Explicitly release capture and reset state — called when the joystick view
    // is hidden (orientation change) to prevent the captured-but-invisible canvas
    // from absorbing all subsequent touch events on the portrait UI.
    cancel() {
        if (this.pid === null) return;
        try { this.cv.releasePointerCapture(this.pid); } catch(e) {}
        this.pid = null; this.x = 0; this.y = 0;
        this.cb(0, 0); this.draw();
    }

    get active() { return this.pid !== null; }

    draw() {
        const c = this.ctx;
        const w = this.cv.width, h = this.cv.height;
        const [cx, cy] = [w/2, h/2];
        const R = this._R(), kr = R * 0.26;
        const act = this.active;

        c.clearRect(0, 0, w, h);

        c.beginPath(); c.arc(cx, cy, R, 0, Math.PI*2);
        c.strokeStyle = act ? '#2196f3' : '#3a3a3a'; c.lineWidth = 2; c.stroke();

        if (act) {
            c.beginPath(); c.arc(cx, cy, R-1, 0, Math.PI*2);
            c.fillStyle = 'rgba(33,150,243,0.06)'; c.fill();
        }

        c.strokeStyle = '#2a2a2a'; c.lineWidth = 1;
        c.beginPath(); c.moveTo(cx-R, cy); c.lineTo(cx+R, cy); c.stroke();
        c.beginPath(); c.moveTo(cx, cy-R); c.lineTo(cx, cy+R); c.stroke();

        const kx = cx + this.x * R, ky = cy + this.y * R;
        const g = c.createRadialGradient(kx-kr*.35, ky-kr*.35, 0, kx, ky, kr);
        g.addColorStop(0, act ? '#90caf9' : '#666');
        g.addColorStop(1, act ? '#1565c0' : '#333');
        c.beginPath(); c.arc(kx, ky, kr, 0, Math.PI*2);
        c.fillStyle = g; c.fill();
        c.strokeStyle = act ? '#64b5f6' : '#555'; c.lineWidth = 1.5; c.stroke();
    }
}

// ============================================================
//  JOG loop  (20 Hz, EMA-smoothed)
// ============================================================
let _jl = {x:0, y:0};   // raw finger position (set by Joystick callbacks)
let _jr = {x:0, y:0};
let _lastJogSent = 0;
let _jogRafHandle = null;  // non-null = loop is running; value = cancelAnimationFrame token

// Send the current joystick velocity.
// force=true  → wsSend  (never dropped; used for zero-velocity stop on release)
// force=false → wsSendJog, rate-limited to 80 ms (drops if buffer backing up)
function _sendJog(force) {
    const pan    = clamp(_jr.x *  1000);
    const tilt   = clamp(_jr.y * -1000);
    const slider = clamp(_jl.x *  1000);   // hsl-slider: right = positive
    const zoom   = clamp(_jl.y *  1000);   // hsl-zoom:   right = zoom in = positive

    // Any movement: immediately clear slotAt so green "at-position" border drops
    // without waiting for the next STATUS packet (mirrors hub display behaviour).
    if (pan !== 0 || tilt !== 0 || slider !== 0 || zoom !== 0) {
        const cs = camSt[selCam];
        if (cs.slotAt !== 0) {
            cs.slotAt = 0;
            refreshPosGrid();
            if (_extActive && _extPage === 'positions') refreshExtPositions();
        }
        // In look-at mode, also deselect the active subject immediately.
        if (camIsLookAt(selCam) && cs.activeLaSubject !== -1) {
            cs.activeLaSubject = -1;
            refreshPosGrid();
        }
    }

    if (force) {
        wsSend(mkJog(selCam, pan, tilt, slider, zoom));
        _lastJogSent = performance.now();
    } else {
        const now = performance.now();
        if (now - _lastJogSent < 80) return;
        _lastJogSent = now;
        wsSendJog(mkJog(selCam, pan, tilt, slider, zoom));
    }
}

// requestAnimationFrame keepalive — one chain, started on touch-down, hard-
// cancelled on touch-up via cancelAnimationFrame so no zombie chains accumulate.
function _jogFrame() {
    _sendJog(false);
    _jogRafHandle = requestAnimationFrame(_jogFrame);
}

function _startJogLoop() {
    if (_jogRafHandle !== null) return;          // already running
    _jogRafHandle = requestAnimationFrame(_jogFrame);
}

function _stopJogLoop() {
    if (_jogRafHandle !== null) {
        cancelAnimationFrame(_jogRafHandle);     // kills the pending callback
        _jogRafHandle = null;
    }
    _sendJog(true);   // guaranteed zero-velocity stop
}

// ============================================================
//  Gamepad  (Bluetooth / USB controller — Gamepad API)
// ------------------------------------------------------------
//   left stick  X  -> slider      right stick X -> pan
//   (left stick Y unused)         right stick Y -> tilt
//   LT / RT triggers -> zoom      (zoom = RT - LT, so both fully
//                                  pressed cancels to 0)
// Drives the *selected* camera through the same jog path as the
// on-screen sticks (_jl / _jr + _sendJog), so the at-position and
// look-at side-effects and the 80 ms rate-limit come along for free.
// ============================================================
let _padRaf   = null;    // non-null while polling a connected pad
let _padDrive = false;   // pad is commanding motion (owes a zero-stop on release)
let _padRest  = false;   // held while other cameras came: it must come to rest first

// Per-axis deadzone with edge rescaling (same shape as the on-screen sticks).
function _padDead(v, dz) {
    const a = Math.abs(v);
    if (a < dz) return 0;
    return Math.sign(v) * (a - dz) / (1 - dz);
}
function _padAxis(gp, i) { return (gp.axes && gp.axes.length > i) ? gp.axes[i] : 0; }
function _padTrig(gp, i) { const b = gp.buttons && gp.buttons[i];
    return b == null ? 0 : (typeof b === 'object' ? b.value : b); }

function _padActivePad() {
    const pads = navigator.getGamepads ? navigator.getGamepads() : [];
    for (const p of pads) if (p && p.connected) return p;
    return null;
}

function _padPoll() {
    const gp = _padActivePad();
    if (gp) {
        const DZ = 0.10, TDZ = 0.04;
        let   slider = _padDead(_padAxis(gp, 0), DZ);   // left stick X
        const pan    = _padDead(_padAxis(gp, 2), DZ);   // right stick X
        const tilt   = _padDead(_padAxis(gp, 3), DZ);   // right stick Y (down = +, as on-screen)
        const lt     = _padDead(_padTrig(gp, 6), TDZ);  // left trigger  -> zoom out
        const rt     = _padDead(_padTrig(gp, 7), TDZ);  // right trigger -> zoom in
        const zoom   = rt - lt;                          // both fully pressed = 0
        if (!camHasSlider(selCam)) slider = 0;           // this mount has no rail

        const held = pan || tilt || slider || zoom;
        if (!held) _padRest = false;
        if (held && !_padRest) {
            _jr.x = pan;    _jr.y = tilt;
            _jl.x = slider; _jl.y = zoom;
            _padDrive = true;
            _sendJog(false);            // rate-limited to 80 ms internally
        } else if (_padDrive) {
            _jr.x = _jr.y = _jl.x = _jl.y = 0;
            _sendJog(true);             // guaranteed zero-velocity stop
            _padDrive = false;
        }
    }
    _padRaf = requestAnimationFrame(_padPoll);
}

function _startPad() { if (_padRaf === null) _padRaf = requestAnimationFrame(_padPoll); }
function _stopPad() {
    if (_padRaf !== null) { cancelAnimationFrame(_padRaf); _padRaf = null; }
    if (_padDrive) { _jr.x = _jr.y = _jl.x = _jl.y = 0; _sendJog(true); _padDrive = false; }
}

// Small auto-hiding toast so the operator knows a controller is live.
let _padToastEl = null, _padToastT = null;
function _padToast(msg) {
    if (!_padToastEl) {
        _padToastEl = document.createElement('div');
        _padToastEl.style.cssText = 'position:fixed;left:50%;bottom:18px;transform:translateX(-50%);' +
            'background:#1565c0;color:#fff;font:600 13px system-ui,sans-serif;padding:8px 14px;' +
            'border-radius:8px;z-index:9999;pointer-events:none;opacity:0;transition:opacity .2s;' +
            'box-shadow:0 4px 16px rgba(0,0,0,.4)';
        document.body.appendChild(_padToastEl);
    }
    _padToastEl.textContent = msg;
    _padToastEl.style.opacity = '1';
    clearTimeout(_padToastT);
    _padToastT = setTimeout(() => { _padToastEl.style.opacity = '0'; }, 2200);
}

if ('getGamepads' in navigator) {
    // Most browsers only surface the pad after the first button press.
    window.addEventListener('gamepadconnected', e => {
        const id = (e.gamepad && e.gamepad.id ? e.gamepad.id.split('(')[0] : 'Controller').trim();
        _padToast('🎮 ' + (id || 'Controller') + ' connected');
        _startPad();
    });
    window.addEventListener('gamepaddisconnected', () => {
        if (!_padActivePad()) { _stopPad(); _padToast('🎮 Controller disconnected'); }
    });
}

// ============================================================
//  Fullscreen  (Fullscreen API — Android Chrome; hidden on iOS where unavailable)
// ============================================================
function toggleFullscreen() {
    const el  = document.documentElement;
    const isFs = !!(document.fullscreenElement || document.webkitFullscreenElement);
    if (isFs) {
        (document.exitFullscreen || document.webkitExitFullscreen || function(){}).call(document);
    } else {
        const req = el.requestFullscreen || el.webkitRequestFullscreen;
        if (req) req.call(el).catch(() => {});
    }
}

function _onFsChange() {
    const isFs = !!(document.fullscreenElement || document.webkitFullscreenElement);
    const btn = document.getElementById('btn-fs');
    if (btn) btn.classList.toggle('active', isFs);
    // Viewport height changes when browser chrome hides — refit joysticks
    if (_curView === 'landscape') requestAnimationFrame(sizeJoysticks);
}
document.addEventListener('fullscreenchange',        _onFsChange);
document.addEventListener('webkitfullscreenchange',  _onFsChange);

// ============================================================
//  Orientation
// ============================================================
let _curView = '';
let _gcMode = false;

function checkOrientation() {
    if (_gcMode) return;   // game-controller view owns the screen until GC is toggled off
    const land = window.innerWidth > window.innerHeight;
    const next = land ? 'landscape' : 'portrait';
    if (next === _curView) return;
    _curView = next;
    // Release pointer captures on whichever set of controls is going offscreen.
    // A captured-but-display:none canvas on Android Chrome absorbs all subsequent
    // touch events, making every button on the new view unresponsive.
    if (next === 'landscape') {
        if (pHslZoom)   pHslZoom.cancel();
        if (pHslSlider) pHslSlider.cancel();
        if (pJoy)       pJoy.cancel();
    } else {
        if (hslZoom)   hslZoom.cancel();
        if (hslSlider) hslSlider.cancel();
        if (joyRight)  joyRight.cancel();
    }
    _stopJogLoop();
    document.getElementById('portrait-view').classList.toggle('show', next==='portrait');
    document.getElementById('landscape-view').classList.toggle('show', next==='landscape');
    if (next === 'landscape') requestAnimationFrame(sizeJoysticks);
    else                      requestAnimationFrame(sizePortraitControls);
}

function sizePortraitControls() {
    const area = document.getElementById('p-ctrl-area');
    if (!area) return;
    const aw  = area.clientWidth - 16;   // subtract padding
    const slW = Math.max(80, Math.min(aw, 420));
    const slH = Math.max(36, Math.min(54, Math.floor(aw * 0.13)));
    if (pHslZoom)   pHslZoom.resize(slW, slH);
    if (pHslSlider) pHslSlider.resize(slW, slH);
    // Size the joystick to the height p-ctrl-area actually got (it now flexes)
    // minus the two sliders — so on a short viewport it shrinks instead of
    // starving the position grid.  Still width-bounded.
    const slidersH = 2 * (slH + 18);                      // 2 slider groups (canvas+label+gap)
    const budget   = area.clientHeight - slidersH - 34;   // padding + gaps
    // EDIT and E-STOP sit in the stick's lower corners, which costs no height
    // at all: the stick's circle (Joystick._R, 0.42 of its square) leaves the
    // corners empty.  Allowed while each button stays 6 px clear of the circle;
    // past that, take whichever is bigger — a stick shrunk until they clear
    // it, or one a line shorter with the buttons dropped beneath it.
    const row  = document.getElementById('p-joy-btns');
    const rowH = row ? row.offsetHeight : 0;
    const btnW = row ? Math.max(0, ...Array.from(row.children).map(b => b.offsetWidth)) : 0;
    const clear = s => {           // nearest point of a corner button to the centre
        const nx = Math.max(0, aw / 2 - btnW), ny = Math.max(0, s / 2 - rowH);
        return Math.hypot(nx, ny) >= 0.42 * s + 6;
    };
    let beside = Math.min(aw, budget, 220);
    while (beside > 90 && !clear(beside)) beside -= 2;
    const below  = Math.min(aw, budget - rowH - 6, 220);
    const joySz  = Math.max(90, beside, below);
    if (row) row.style.marginTop = (beside >= below) ? -(rowH + 6) + 'px' : '';
    if (pJoy)       pJoy.resize(joySz);
}

function sizeJoysticks() {
    const joyArea = document.getElementById('joy-area');
    if (!joyArea) return;
    const pw  = (joyArea.clientWidth / 2) - 20;
    const slW = Math.max(80, Math.min(pw, 360));
    // Size arcs first so arc-row gains its natural height.  With the focus
    // button between them, each gives up half of it plus a gap.
    const arcW = focusBtnsOn ? Math.max(80, slW - 32) : slW;
    if (arcSZ) arcSZ.resize(arcW);
    if (arcPT) arcPT.resize(arcW);
    // Remaining height for controls (joy-area height minus arc row)
    const arcRow = document.getElementById('arc-row');
    const arcH   = arcRow ? arcRow.offsetHeight : 0;
    const ph  = Math.max(60, joyArea.clientHeight - arcH - 16);
    // Right joystick: square, bounded by both dimensions
    const sz  = Math.max(60, Math.min(ph, pw, 340));
    if (joyRight) joyRight.resize(sz);
    // Left sliders: wide (full left panel), height splits available space evenly
    const slH = Math.max(40, Math.min(Math.floor((ph - 16) / 2), 80));
    if (hslZoom)   hslZoom.resize(slW, slH);
    if (hslSlider) hslSlider.resize(slW, slH);
}

// ============================================================
//  Extended view  — state, page navigation, build + refresh
// ============================================================
let _extActive   = false;
let _extPage     = 'positions';
let extJoy       = null;
let extHslZoom   = null, extHslSlider = null;
// Positions page jog controls
let extPosJoy       = null;
let extPosHslZoom   = null, extPosHslSlider = null;
let extPosDialPT    = null, extPosDialSZ    = null;
let _extSetMode   = false;  // true: SET armed — cell click stores, cam click stores all
let _extClearMode = false;  // true: CLEAR armed — cell click clears, cam click clears all 10
let _extLaSetMode = false;  // true: selCam is LA, SET pressed, waiting for slot pick (step 3→4)
const _EXT_KEY   = 'cc_extended_view';

function _extAutoDetect() {
    return window.matchMedia('(min-width: 1024px)').matches && navigator.maxTouchPoints > 0;
}
function _loadExtPref() {
    try { const v = localStorage.getItem(_EXT_KEY); if (v !== null) return v === '1'; } catch(e) {}
    return _extAutoDetect();
}
function _saveExtPref(on) {
    try { localStorage.setItem(_EXT_KEY, on ? '1' : '0'); } catch(e) {}
}

function setGcView(on) {
    _gcMode = on;
    if (on) {
        // Drop any on-screen jog widgets — the physical pad handles motion now.
        [pHslZoom, pHslSlider, pJoy, hslZoom, hslSlider, joyRight]
            .forEach(w => w && w.cancel && w.cancel());
        _stopJogLoop();
        _curView = 'gc';
        document.getElementById('portrait-view').classList.remove('show');
        document.getElementById('landscape-view').classList.remove('show');
        document.getElementById('ext-view').classList.remove('show');
        document.getElementById('gc-view').classList.add('show');
        refreshCamBtns();
        refreshPosGrid();
        showSelPresets();
        setWsSt(!!(ws && ws.readyState === WebSocket.OPEN));
    } else {
        closeMove();                     // its controls belong to this screen
        _curView = '';
        document.getElementById('gc-view').classList.remove('show');
        checkOrientation();
    }
}

// GC on the Extended view: a game controller does the moving, so the Home
// page drops its faders and stick (layout in the #ext-view.gc rules).  The pad
// itself is read in every view; this is only what the screen shows.
// Remembered per device, like the view itself.
const _EXT_GC_KEY = 'cc_ext_gc';
let _extGc = false;
function _loadExtGcPref() {
    try { return localStorage.getItem(_EXT_GC_KEY) === '1'; } catch(e) { return false; }
}
function setExtGc(on) {
    _extGc = on;
    try { localStorage.setItem(_EXT_GC_KEY, on ? '1' : '0'); } catch(e) {}
    document.getElementById('ext-view').classList.toggle('gc', on);
    document.getElementById('btn-ext-gc').classList.toggle('on', on);
    if (on) {
        // A stick or fader mid-drag as it is hidden would hold its capture and
        // keep the mount moving: drop them, and stop whatever they started.
        [extPosJoy, extPosHslZoom, extPosHslSlider]
            .forEach(w => w && w.cancel && w.cancel());
        _stopJogLoop();
    } else {
        requestAnimationFrame(sizeExtPosControls);   // sized while hidden: never
    }
}

function setExtView(on) {
    _extActive = on;
    _saveExtPref(on);
    if (on) {
        [pHslZoom, pHslSlider, pJoy, hslZoom, hslSlider, joyRight]
            .forEach(w => w && w.cancel && w.cancel());
        _stopJogLoop();
        _curView = 'extended';
        document.getElementById('portrait-view').classList.remove('show');
        document.getElementById('landscape-view').classList.remove('show');
        document.getElementById('ext-view').classList.add('show');
        showExtPage(_extPage);
    } else {
        [extJoy, extHslZoom, extHslSlider]
            .forEach(w => w && w.cancel && w.cancel());
        _stopJogLoop();
        _curView = '';
        document.getElementById('ext-view').classList.remove('show');
        checkOrientation();
    }
    refreshAir();
}

// Config's two pages: "cameras", and "mounts" with the pairing and the borders.
let _cfgSub = 'cameras';
function showCfgSub(sub) {
    _cfgSub = sub;
    document.querySelectorAll('#cfg-pages button').forEach(b =>
        b.classList.toggle('active', b.dataset.sub === sub));
    document.getElementById('cfg-hold').hidden = sub !== 'cameras';
    document.getElementById('ext-config-cams').classList.toggle('hide', sub !== 'cameras');
    document.getElementById('cfg-mounts').classList.toggle('show', sub === 'mounts');
    if (sub === 'mounts') { reqMountTable(); refreshMounts(); askMoreNames(); locAsk(); }
}

function showExtPage(page) {
    _extPage = page;
    document.querySelectorAll('.ext-tab').forEach(t =>
        t.classList.toggle('active', t.dataset.page === page));
    document.querySelectorAll('.ext-page').forEach(p =>
        p.classList.toggle('show', p.id === 'ext-page-' + page));
    if      (page === 'positions') { refreshExtPositions(); requestAnimationFrame(sizeExtPosControls); }
    else if (page === 'camera') {
        document.getElementById('ext-page-camera').appendChild(document.getElementById('cam-panel'));
        camShowMode(_camMode);
    }
    else if (page === 'config') {
        // Request fresh CONFIG_REPORT from every connected mount so orientation
        // toggle chips reflect current hardware state (oriByte stays null until received).
        for (const i of shownCams())
            if (camSt[i].connected) { wsSend(mkGetConfig(i)); wsSend(mkGetSubjects(i)); }
        refreshExtConfig();
        showCfgSub(_cfgSub);
    }
}

// ---- Status tiles ----
function onExtPosClick(slot) {
    onPosClick(slot);
}

// ---- Positions overview page ----
function buildExtPositionsTable() {
    const table = document.getElementById('ext-pos-table');
    if (!table) return;
    table.innerHTML = '';
    noCams(table);
    for (const i of shownCams()) {
        const row = document.createElement('div');
        row.className = 'ext-pos-row';
        row.dataset.air = i;
        const lbl = document.createElement('div');
        lbl.className = 'ext-pos-cam-lbl';
        lbl.id = 'ext-pos-cam-lbl-' + i;
        lbl.textContent = camName(i);
        lbl.style.color = camAccent(i);
        // EDIT armed: the row's name renames the camera, like its CAM button.
        lbl.addEventListener('click', () => { if (uiMode === 'edit') renameCamera(i); });
        row.appendChild(lbl);
        const cells = document.createElement('div');
        cells.className = 'ext-pos-cells';
        for (let s = 0; s < NUM_SLOTS; s++) {
            const cell = document.createElement('div');
            cell.className = 'ext-pcell';
            cell.id = 'ext-pcell-' + i + '-' + s;
            cell.textContent = s + 1;          // names arrive with the first refresh
            cell.addEventListener('click', () => {
                const cs2 = camSt[i];
                if (!cs2.connected) return;            // camera offline
                // EDIT mode: rename label for this slot
                if (uiMode === 'edit') {
                    const cur = loadLabel(i, s) || String(s + 1);
                    const lbl = prompt('Label for slot ' + (s + 1) + ':', cur);
                    if (lbl === null) return;
                    if (lbl.trim() === '') clearLabel(i, s);
                    else saveLabel(i, s, lbl.trim());
                    refreshExtPositions();
                    return;
                }
                if (camIsLookAt(i) && s >= 8) {
                    // LA nav arrows — a look-at move or a slide to that end
                    laArrow(i, (s === 8) ? 0 : 1);   // 0=left/min, 1=right/max
                    return;
                }
                // LA SET mode: pick slot to kick off AddSubjectStart
                if (camIsLookAt(i) && i === selCam && _extLaSetMode) {
                    cs2.calibSubjectId = s;
                    wsSend(mkAddSubjectStart(i, s, ''));
                    _extLaSetMode = false;
                    refreshExtPositions();
                    return;
                }
                // SET armed: store current position to this slot, then disarm
                if (_extSetMode) {
                    wsSend(mkStorePos(i, s));
                    _extSetMode = false;
                    refreshExtPositions();
                    return;
                }
                // CLEAR armed: clear this slot
                if (_extClearMode) {
                    if (cs2.slotOccupied & (1 << s)) wsSend(mkClearPos(i, s));
                    refreshExtPositions();
                    return;
                }
                // Normal: recall
                if (!(cs2.slotOccupied & (1 << s))) return;
                if (camIsLookAt(i)) {
                    // LA mode: switch subject (pan/tilt tracks it), toggle deselect
                    if (cs2.activeLaSubject === s) {
                        cs2.activeLaSubject = -1;
                    } else {
                        cs2.activeLaSubject = s;
                        wsSend(mkSwitchSubject(i, s));
                    }
                    refreshExtPositions();
                } else {
                    wsSend(mkGotoSlot(i, s));
                }
            });
            cells.appendChild(cell);
        }
        row.appendChild(cells);
        // Focus button between the tenth position and the dials, as on the PC
        // app's grid.  Hidden unless switched on under Camera.
        const fb = document.createElement('button');
        fb.className = 'focus-btn';
        fb.id = 'ext-focus-' + i;
        fb.dataset.cam = i;
        wireFocusBtn(fb);
        row.appendChild(fb);
        // Per-row speed dials: SZ then PT — tap to cycle preset 1→2→3→4→1
        const dialWrap = document.createElement('div');
        dialWrap.className = 'ext-pos-dials';
        [['sz','SZ'],['pt','PT']].forEach(([which, dlbl]) => {
            const wrap = document.createElement('div');
            wrap.className = 'ext-pos-dial-wrap';
            wrap.style.cursor = 'pointer';
            const cv = document.createElement('canvas');
            cv.id = 'ext-pos-dial-' + which + '-' + i;
            cv.className = 'ext-pos-dial-cv';
            const lblEl = document.createElement('div');
            lblEl.className = 'ext-pos-dial-lbl';
            lblEl.textContent = dlbl;
            wrap.appendChild(cv); wrap.appendChild(lblEl);
            wrap.addEventListener('click', () => {
                const cs2 = camSt[i];
                if (!cs2.connected) return;
                if (which === 'sz' && !camHasSlider(i)) return;   // dormant — no slider
                const cur = (which === 'sz') ? cs2.activeSlPreset : cs2.activePtPreset;
                const next = (cur % 4) + 1;
                const grp = (which === 'sz') ? GROUP_SLIDER_ZOOM : GROUP_PAN_TILT;
                const p = new Uint8Array(2); p[0] = grp; p[1] = next;
                wsSend(buildPkt(i, CMD_SET_ACTIVE_PRESET, p));
                // Nothing moves here.  A dial shows what the MOUNT reports, not
                // what we just asked it for: STATUS carries the active presets,
                // and the handler for it redraws this page.  Updating locally
                // first made the dial answer for the mount — so a command lost
                // on the radio left the display showing a speed the rig was not
                // running at, which is the one thing a speed indicator must
                // never do.  Every other dial in this app already waited; this
                // page was the exception.
            });
            dialWrap.appendChild(wrap);
        });
        row.appendChild(dialWrap);
        table.appendChild(row);
    }
}

// Draw a compact preset arc dial onto a canvas element.
function _drawPosPresetDial(cv, preset, color) {
    const dpr = window.devicePixelRatio || 1;
    const sz  = 40;
    cv.width  = sz * dpr; cv.height = sz * dpr;
    const c = cv.getContext('2d');
    c.scale(dpr, dpr);
    const cx = sz/2, cy = sz/2;
    const R = sz*0.36, tw = sz*0.10, iw = sz*0.08;
    const startA = Math.PI*0.7, sweepA = Math.PI*1.6;
    const n = Math.max(0, Math.min(4, preset));
    c.clearRect(0, 0, sz, sz);
    c.beginPath(); c.arc(cx,cy,R,startA,startA+sweepA);
    c.strokeStyle='#1a1a1a'; c.lineWidth=tw; c.lineCap='round'; c.stroke();
    if (n > 0) {
        c.beginPath(); c.arc(cx,cy,R,startA,startA+(n/4)*sweepA);
        c.strokeStyle=color; c.lineWidth=iw; c.lineCap='round'; c.stroke();
    }
    c.fillStyle = n > 0 ? color : '#444';
    c.font = `bold ${Math.round(sz*0.30)}px system-ui,sans-serif`;
    c.textAlign='center'; c.textBaseline='middle';
    c.fillText(n > 0 ? n : '—', cx, cy);
}

function refreshExtPositions() {
    const setBtn   = document.getElementById('ext-pos-set-btn');
    const clearBtn = document.getElementById('ext-pos-clear-btn');
    const selCs    = selCam > 0 ? camSt[selCam] : null;
    const selLa    = selCam > 0 && camIsLookAt(selCam);
    const waitSetB = selLa && selCs && selCs.calibPhase === CP_WAIT_SET_B;
    const setArmed = _extSetMode || _extLaSetMode || waitSetB;
    if (setBtn) {
        setBtn.classList.toggle('armed', setArmed);
        setBtn.textContent = (waitSetB || _extLaSetMode) ? 'SET ✓' : 'SET';
    }
    if (clearBtn) clearBtn.classList.toggle('clear-armed', _extClearMode);

    // Position cells and per-row speed dials
    for (const i of shownCams()) {
        const cs    = camSt[i];
        const la    = camIsLookAt(i);
        const color = camAccent(i);
        for (let s = 0; s < NUM_SLOTS; s++) {
            const cell = document.getElementById('ext-pcell-' + i + '-' + s);
            if (!cell) continue;
            if (la && s >= 8) {
                cell.textContent = s === 8 ? '◀' : '▶';
                const dir = s === 8 ? 'left' : 'right';
                const arr = cs.laArrow;
                let cls = 'ext-pcell la-arrow';
                if (arr === dir && _flashOn)   cls += ' la-moving';
                else if (arr === dir+'-done')  cls += ' la-done';
                cell.className = cls;
                continue;
            }
            const occ = !!(cs.slotOccupied & (1 << s));
            // A position's name shows while it holds a shot, as on the PC app;
            // a look-at subject's shows regardless, as before.
            const named = (occ || la) && loadLabel(i, s);
            cell.textContent = named || (s + 1);
            // LA subjects: green = currently tracked subject (activeLaSubject), not slotAt
            const at  = la ? (s === cs.activeLaSubject) : !!(cs.slotAt & (1 << s));
            const tgt = (cs.targetSlot !== 0xFF && cs.targetSlot === s);
            let cls = 'ext-pcell';
            // Structured exactly as the portrait grid: stay in the `moving`
            // branch for the whole flash and mark the off-beat with `flash-off`.
            //
            // Testing `tgt && _flashOn` instead dropped OUT of the branch on the
            // off-beat and fell through to `stored`, so a saved slot being moved
            // to flashed between yellow and the colour that means "occupied"
            // rather than yellow-to-grey.  The cell was telling the truth twice
            // a second and contradicting itself.
            if (tgt) {
                cls += ' moving';
                if (!_flashOn) cls += ' flash-off';
            }
            else if (occ && at)     cls += ' at-pos';
            else if (occ)           cls += ' stored';
            if (uiMode === 'edit')  cls += ' edit-mode';
            if (named)              cls += ' named';
            cell.className = cls;
        }
        // Per-row speed dials
        const cvSZ = document.getElementById('ext-pos-dial-sz-' + i);
        const cvPT = document.getElementById('ext-pos-dial-pt-' + i);
        if (cvSZ) _drawPosPresetDial(cvSZ,
                      (cs.connected && camHasSlider(i)) ? cs.activeSlPreset : 0, color);
        if (cvPT) _drawPosPresetDial(cvPT, cs.connected ? cs.activePtPreset : 0, color);
    }
}

// ---- Config page ----
// Orientation bit definitions: [mask, short label, tooltip]
const _ORI_FLAGS = [
    [ORI_PAN_INV,    'Pan ⇄',    'Invert pan direction'],
    [ORI_TILT_INV,   'Tilt ⇅',   'Invert tilt direction'],
    [ORI_SLIDER_INV, 'Slider ⇄', 'Invert slider direction'],
    [ORI_ZOOM_INV,   'Zoom ⇄',   'Invert zoom direction'],
    [ORI_LANC_ZOOM,  'LANC',      'Use LANC for zoom control'],
    [ORI_HAS_SLIDER, 'Has Slider','Physical slider axis present'],
    [ORI_LOOK_AT,    'Look-At',   'Look-At tracking mode'],
];

function buildExtConfig() {
    const container = document.getElementById('ext-config-cams');
    if (!container) return;
    container.innerHTML = '';

    // Speed group descriptors: [key, label, group-const, count, spd-unit, acc-unit]
    const SPD_SECS = [
        ['pt', 'Pan / Tilt', GROUP_PAN_TILT,    4, 'deg/s',  'deg/s²'],
        ['sl', 'Slider',     GROUP_SLIDER_ZOOM,  4, 'mm/s',   'mm/s²' ],
        ['zm', 'Zoom',       GROUP_ZOOM,         1, 'spd',    'acc'   ],
    ];

    noCams(container);
    for (const i of shownCams()) {
        const accent = camAccent(i);
        const card = document.createElement('div');
        card.className = 'ext-config-cam';
        card.style.borderLeftColor = accent;

        // ---- Header ----
        card.innerHTML = '<div class="ext-cfg-name">'
            + '<div class="ext-cfg-dot" id="ext-cfg-dot' + i + '"></div>'
            + '<span style="color:' + accent + '" id="ext-cfg-nm-' + i + '">'
            + escHtml(camName(i)) + '</span>'
            + '</div>';

        // ---- Action buttons (top) ----
        const actRow = document.createElement('div');
        actRow.className = 'ext-cfg-actions';
        [
            ['ext-cfg-home-zm-'+i, '⌂ Home Zoom',   'home', () => findHome(i, AXIS_ZOOM)],
            ['ext-cfg-home-sl-'+i, '⌂ Home Slider', 'home', () => findHome(i, AXIS_SLIDER)],
        ].forEach(([id, lbl, cls, fn]) => {
            const b = document.createElement('button');
            b.id = id; b.textContent = lbl;
            b.className = 'ext-cfg-act' + (cls ? ' '+cls : '');
            b.addEventListener('click', fn);
            actRow.appendChild(b);
        });
        const refGap = document.createElement('div');
        refGap.style.height = '6px';
        actRow.appendChild(refGap);
        const refBtn = document.createElement('button');
        refBtn.id = 'ext-cfg-ref-'+i; refBtn.textContent = '◎ Set Ref 0/0';
        refBtn.className = 'ext-cfg-act refbtn';
        refBtn.addEventListener('click', () => setRefHere(i));
        actRow.appendChild(refBtn);
        card.appendChild(actRow);

        // ---- Speed preset sections ----
        SPD_SECS.forEach(([key, lbl, grp, count, uSpd, uAcc]) => {
            const sec = document.createElement('div');
            sec.className = 'ext-spd-section';
            sec.innerHTML = '<div class="ext-spd-hdr">' + lbl + '</div>';
            for (let p = 1; p <= count; p++) {
                const row = document.createElement('div');
                row.className = 'ext-spd-row';

                // Preset number label (blank for single-preset zoom)
                const numLbl = document.createElement('span');
                numLbl.className = 'ext-spd-lbl';
                numLbl.textContent = count > 1 ? p : '';
                row.appendChild(numLbl);

                // Speed input
                const sIn = document.createElement('input');
                sIn.type = 'number'; sIn.min = '1'; sIn.step = '1';
                sIn.className = 'ext-spd-inp';
                sIn.id = 'ext-spd-'+key+'-s-'+i+'-'+p;
                row.appendChild(sIn);

                const uSpdEl = document.createElement('span');
                uSpdEl.className = 'ext-spd-unit';
                uSpdEl.textContent = uSpd;
                row.appendChild(uSpdEl);

                // Accel input
                const aIn = document.createElement('input');
                aIn.type = 'number'; aIn.min = '1'; aIn.step = '1';
                aIn.className = 'ext-spd-inp';
                aIn.id = 'ext-spd-'+key+'-a-'+i+'-'+p;
                row.appendChild(aIn);

                const uAccEl = document.createElement('span');
                uAccEl.className = 'ext-spd-unit';
                uAccEl.textContent = uAcc;
                row.appendChild(uAccEl);

                // Send on change (blur keeps typing comfortable)
                const _i=i, _grp=grp, _p=p;
                const send = () => _extSendSpeed(_i, _grp, _p, sIn, aIn);
                sIn.addEventListener('change', send);
                aIn.addEventListener('change', send);

                sec.appendChild(row);
            }
            card.appendChild(sec);
        });

        // ---- Stall detection thresholds (under Zoom) ----
        const stallSec = document.createElement('div');
        stallSec.className = 'ext-spd-section';
        stallSec.innerHTML = '<div class="ext-spd-hdr">Stall Detection</div>';
        [
            ['Slider', AXIS_SLIDER, 'ext-thresh-sl-'+i],
            ['Zoom',   AXIS_ZOOM,   'ext-thresh-zm-'+i],
        ].forEach(([axLbl, axis, inpId]) => {
            const row = document.createElement('div');
            row.className = 'ext-spd-row';
            const lblEl = document.createElement('span');
            lblEl.className = 'ext-spd-unit';
            lblEl.style.cssText = 'width:34px;flex-shrink:0;color:var(--text);';
            lblEl.textContent = axLbl;
            row.appendChild(lblEl);
            const inp = document.createElement('input');
            inp.type = 'number'; inp.min = '0'; inp.max = '255'; inp.step = '1';
            inp.className = 'ext-spd-inp';
            inp.id = inpId;
            const _i = i, _axis = axis;
            inp.addEventListener('change', () => {
                const v = Math.max(0, Math.min(255, parseInt(inp.value) || 0));
                inp.value = v;
                if (camSt[_i].connected) {
                    if (_axis === AXIS_SLIDER) camSt[_i].slThresh = v;
                    else                       camSt[_i].zmThresh = v;
                    wsSend(mkSetStallThreshold(_i, _axis, v));
                }
            });
            row.appendChild(inp);
            const unit = document.createElement('span');
            unit.className = 'ext-spd-unit';
            unit.textContent = '0–255';
            row.appendChild(unit);
            stallSec.appendChild(row);
        });
        card.appendChild(stallSec);

        // ---- Rail geometry (reported by the mount, set in the PC app) ----
        // Read-only here on purpose: the tilt is a physical property of how the
        // rig is rigged, not a per-show setting, so it is set once in the PC app
        // and mirrored everywhere else.  Shown so that a wrong value can be spotted
        // from the phone at the rig, where the PC app may not be to hand.
        const geoSec = document.createElement('div');
        geoSec.className = 'ext-spd-section';
        geoSec.id = 'ext-cfg-geo-sec-' + i;
        geoSec.innerHTML = '<div class="ext-spd-hdr">Rail Geometry</div>';
        {
            const row = document.createElement('div');
            row.className = 'ext-spd-row';
            const lblEl = document.createElement('span');
            lblEl.className = 'ext-spd-unit';
            lblEl.style.cssText = 'width:64px;flex-shrink:0;color:var(--text);';
            lblEl.textContent = 'Tilt';
            row.appendChild(lblEl);
            const inp = document.createElement('input');
            inp.type = 'number'; inp.min = '-90'; inp.max = '90'; inp.step = '0.5';
            inp.className = 'ext-spd-inp';
            inp.id = 'ext-tilt-' + i;
            const _i2 = i;
            // Same rule as every other box on this page: it goes to the mount
            // when the box is LEFT, not per keystroke.  'change' is blur or
            // Enter; typing "-21" would otherwise send "-" then "-2" on the way.
            inp.addEventListener('change', () => {
                let v = parseFloat(inp.value);
                if (!isFinite(v)) v = 0;
                v = Math.max(-90, Math.min(90, Math.round(v * 2) / 2));
                inp.value = v.toFixed(1);
                const cs = camSt[_i2];
                if (!cs.connected || cs.oriByte === null) return;
                cs.sliderTilt = v;
                wsSend(mkSetOrientation(_i2, cs.oriByte, v));
            });
            row.appendChild(inp);
                const hint = document.createElement('span');
            hint.className = 'ext-spd-unit';
            hint.textContent = 'deg, 0 = horizontal';
            row.appendChild(hint);
            geoSec.appendChild(row);
        }
        card.appendChild(geoSec);

        // ---- Orientation flags (one per line) ----
        const oriSec = document.createElement('div');
        oriSec.className = 'ext-ori-section';
        oriSec.innerHTML = '<div class="ext-ori-hdr">Mount Options</div>';
        oriSec.id = 'ext-cfg-ori-sec-' + i;
        _ORI_FLAGS.forEach(([mask, lbl, title]) => {
            const flagRow = document.createElement('div');
            flagRow.className = 'ext-ori-flag-row';
            const lblEl = document.createElement('span');
            lblEl.className = 'ext-ori-flag-lbl';
            lblEl.textContent = lbl;
            lblEl.title = title;
            const btn = document.createElement('button');
            btn.className = 'ext-ori-btn';
            btn.dataset.mask = mask;
            const _i = i;
            btn.addEventListener('click', () => _extToggleOri(_i, mask));
            flagRow.appendChild(lblEl);
            flagRow.appendChild(btn);
            oriSec.appendChild(flagRow);
        });
        card.appendChild(oriSec);

        // ---- Find Limits (bottom) — measures full travel of each axis.
        // The hub + a phone is a complete rig with no PC and no console, so this
        // has to live here too; without it a phone-only setup can't set up a
        // mount from scratch.
        const limSec = document.createElement('div');
        limSec.className = 'ext-cfg-limits';
        limSec.innerHTML = '<div class="ext-spd-hdr">Find Limits</div>';
        const limRow = document.createElement('div');
        limRow.className = 'ext-cfg-limrow';
        [
            ['ext-cfg-lim-sl-'+i, 'Slider', AXIS_SLIDER],
            ['ext-cfg-lim-zm-'+i, 'Zoom',   AXIS_ZOOM],
        ].forEach(([id, lbl, axis]) => {
            const b = document.createElement('button');
            b.id = id; b.textContent = lbl;
            b.className = 'ext-cfg-act limbtn';
            const _i = i, _axis = axis;
            b.addEventListener('click', () => {
                if (!camSt[_i].connected) return;
                if (!confirm('Find Limits drives ' + lbl.toLowerCase() +
                             ' to BOTH ends of its travel on CAM ' + _i +
                             '.\n\nMake sure the mount is clear to move.')) return;
                wsSend(mkFindLimits(_i, _axis));
                homingAsked(_i, _axis);         // at the end of it the axis is homed too
            });
            limRow.appendChild(b);
        });
        limSec.appendChild(limRow);
        card.appendChild(limSec);

        container.appendChild(card);
    }
}

function _extSendSpeed(cam, group, preset, sEl, aEl) {
    if (!camSt[cam].connected) return;
    const spd = Math.max(1, Math.round(parseFloat(sEl.value) || 1));
    const acc = Math.max(1, Math.round(parseFloat(aEl.value) || 1));
    sEl.value = spd;
    aEl.value = acc;
    wsSend(mkSetSpeedPreset(cam, group, preset, spd, acc));
    // Optimistically update local cache so refreshExtConfig() reflects it immediately
    const cs = camSt[cam];
    if (group === GROUP_PAN_TILT   && cs.ptPresets) cs.ptPresets[preset-1] = {spd, acc};
    if (group === GROUP_SLIDER_ZOOM && cs.slPresets) cs.slPresets[preset-1] = {spd, acc};
    if (group === GROUP_ZOOM        && cs.zmPreset)  cs.zmPreset             = {spd, acc};
}

function _extToggleOri(cam, mask) {
    const cs = camSt[cam];
    if (!cs.connected || cs.oriByte === null) return;
    cs.oriByte ^= mask;                              // flip bit locally
    wsSend(mkSetOrientation(cam, cs.oriByte));       // send to mount
    // Teensy echoes a CONFIG_REPORT which will update oriByte authoritatively
    refreshExtConfig();
}

function refreshExtConfig() {
    for (const i of shownCams()) {
        const cs        = camSt[i];
        const connected = cs.connected;
        const oriKnown  = cs.oriByte !== null;

        // Connection dot
        const dot = document.getElementById('ext-cfg-dot' + i);
        if (dot) dot.className = 'ext-cfg-dot' + (connected ? ' on' : '');

        // Action buttons
        ['ext-cfg-home-sl-'+i, 'ext-cfg-home-zm-'+i, 'ext-cfg-ref-'+i,
         'ext-cfg-lim-sl-'+i, 'ext-cfg-lim-zm-'+i].forEach(id => {
            const b = document.getElementById(id);
            if (b) b.disabled = !connected;
        });

        // Speed inputs — populate from camSt when not actively editing
        const _setInp = (id, val) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.disabled = !connected;
            // Don't overwrite value while the user is typing in that field
            if (val !== undefined && document.activeElement !== el) el.value = val;
        };
        for (let p = 1; p <= 4; p++) {
            const ptP = cs.ptPresets && cs.ptPresets[p-1];
            _setInp('ext-spd-pt-s-'+i+'-'+p, ptP ? ptP.spd : undefined);
            _setInp('ext-spd-pt-a-'+i+'-'+p, ptP ? ptP.acc : undefined);
            const slP = cs.slPresets && cs.slPresets[p-1];
            _setInp('ext-spd-sl-s-'+i+'-'+p, slP ? slP.spd : undefined);
            _setInp('ext-spd-sl-a-'+i+'-'+p, slP ? slP.acc : undefined);
        }
        _setInp('ext-spd-zm-s-'+i+'-1', cs.zmPreset ? cs.zmPreset.spd : undefined);
        _setInp('ext-spd-zm-a-'+i+'-1', cs.zmPreset ? cs.zmPreset.acc : undefined);

        // Stall threshold inputs
        _setInp('ext-thresh-sl-'+i, cs.slThresh !== null ? cs.slThresh : undefined);
        _setInp('ext-thresh-zm-'+i, cs.zmThresh !== null ? cs.zmThresh : undefined);

        // Rail geometry — only meaningful on a mount that has a slider
        const geo = document.getElementById('ext-cfg-geo-sec-' + i);
        if (geo) geo.style.display = (oriKnown && (cs.oriByte & 0x04)) ? '' : 'none';
        _setInp('ext-tilt-' + i,
                 (cs.sliderTilt === null) ? undefined : cs.sliderTilt.toFixed(1));

        // Orientation toggles — disabled until CONFIG_REPORT received
        document.querySelectorAll('#ext-cfg-ori-sec-' + i + ' .ext-ori-btn').forEach(btn => {
            const mask = parseInt(btn.dataset.mask);
            btn.disabled = !oriKnown;
            const on = oriKnown && !!(cs.oriByte & mask);
            btn.classList.toggle('on', on);
        });
    }
}

// ---- Refresh all + size controls ----
function refreshExtAll() {
    if (!_extActive) return;
    const extDot = document.getElementById('ext-ws-dot');
    if (extDot) extDot.className =
        'ws-dot' + ((ws && ws.readyState === WebSocket.OPEN) ? ' on' : '');
    if      (_extPage === 'positions') refreshExtPositions();
    else if (_extPage === 'config')    refreshExtConfig();
}

function sizeExtPosControls() {
    const sliders = document.getElementById('ext-pos-sliders');
    if (!sliders || !sliders.offsetParent) return;
    const strip   = document.querySelector('.ext-pos-ctrl-strip');
    const joyWrap = document.getElementById('ext-pos-joy-wrap');
    const stripH  = strip ? strip.clientHeight : 240;
    // Joystick size drives the column width
    const joySz   = Math.max(80, Math.min(stripH - 30, 300));
    const colW    = joySz + 16; // joy size + horizontal padding
    sliders.style.width = colW + 'px';
    if (joyWrap) joyWrap.style.width = colW + 'px';
    if (extPosJoy) extPosJoy.resize(joySz);
    // Sliders fill the column width
    const slW = colW - 16;
    const slH = 40;
    if (extPosHslSlider) extPosHslSlider.resize(slW, slH);
    if (extPosHslZoom)   extPosHslZoom.resize(slW, slH);
}

function sizeExtControls() {
    const right = document.querySelector('.ext-detail-right');
    if (!right || !right.offsetParent) return;
    const w = right.clientWidth - 20;
    const h = right.clientHeight;
    const slW = Math.max(80, Math.min(w, 400));
    const slH = Math.max(36, Math.min(54, 50));
    const joySz = Math.max(80, Math.min(w, h - 290, 300));
    if (extHslZoom)   extHslZoom.resize(slW, slH);
    if (extHslSlider) extHslSlider.resize(slW, slH);
    if (extJoy)       extJoy.resize(joySz);
}

// ============================================================
//  Focus buttons
// ============================================================
// One tap = one Auto Focus on that camera, the command the camera panel's
// button sends — the PC app's crosshair.  Off by default and remembered per
// device: on a rig without Blackmagic cameras it is a button that can never do
// anything, sitting in the way of the positions.
const _FOCUS_KEY = 'cc_focus_buttons';
let focusBtnsOn = false;
try { focusBtnsOn = localStorage.getItem(_FOCUS_KEY) === '1'; } catch (e) {}

function focusSvg() {
    // The PC app's proportions: stroke 8% of the button, ticks ending 40% of
    // the way in from the ring.
    return '<svg viewBox="0 0 100 100" aria-hidden="true">'
         + '<circle class="fb-fill" cx="50" cy="50" r="45"/>'
         + '<circle cx="50" cy="50" r="45" fill="none" stroke="currentColor" stroke-width="8"/>'
         + '<path d="M50 5V32M95 50H68M50 95V68M5 50H32" stroke="currentColor"'
         + ' stroke-width="8" stroke-linecap="round"/></svg>';
}
function focusCamOf(btn) {
    return btn.dataset.cam === 'sel' ? selCam : parseInt(btn.dataset.cam, 10);
}
function wireFocusBtn(btn) {
    btn.innerHTML = focusSvg();
    btn.title = 'Auto focus';
    btn.setAttribute('aria-label', 'Auto focus');
    btn.addEventListener('click', e => {
        e.stopPropagation();
        const m = focusCamOf(btn);
        if (camLinkState(m) !== 'ready') return;
        camSend(m, bmdAutofocus());
        // Green for as long as the camera panel's Auto Focus flashes: the
        // command LEFT, and nothing more can be known.
        btn.classList.add('sent');
        clearTimeout(btn._flashT);
        btn._flashT = setTimeout(() => btn.classList.remove('sent'), 400);
    });
}
function refreshFocusBtns() {
    document.querySelectorAll('.focus-btn').forEach(b => {
        b.classList.toggle('show', focusBtnsOn);
        b.disabled = camLinkState(focusCamOf(b)) !== 'ready';
    });
    const gc = document.getElementById('gc-pos-grid');
    if (gc) gc.classList.toggle('with-focus', focusBtnsOn);
}
function setFocusBtns(on) {
    focusBtnsOn = on;
    try { localStorage.setItem(_FOCUS_KEY, on ? '1' : '0'); } catch (e) {}
    const t = document.getElementById('camc-focus-opt');
    if (t) t.classList.toggle('on', on);
    refreshFocusBtns();
    // Landscape narrows its speed arcs to make room between them.
    if (_curView === 'landscape') requestAnimationFrame(sizeJoysticks);
    if (_moveOpen) requestAnimationFrame(sizeMoveControls);
}

// ============================================================
//  Run — the PC app's, run BY THE MOUNT
// ============================================================
// Arm Run, then tap a camera: it cycles its stored positions — or, on a
// look-at mount, bounces between the rail's ends following its subject — until
// its button is tapped again.  The MOUNT runs it (shared/pos_run.h and the
// look-at run beside it), not this page, so it carries on when the phone locks
// or leaves the page.  Every button follows what the mount reports in STATUS
// byte [10], so a run started on the PC app shows here and the other way round.
let _runMode = false;

function toast(msg) { _padToast(msg); }

function camRunning(i) {
    const f = camSt[i] && camSt[i].runFlags;
    return !!(f && (f & (STATUS_RUN_POSITIONS | STATUS_RUN_LOOK_AT)));
}

function setRunMode(on) {
    _runMode = on;
    if (on && uiMode !== 'move') setUiMode('move');   // Run and SET/EDIT/CLEAR exclude
    if (on && (_extSetMode || _extClearMode || _extLaSetMode)) {
        _extSetMode = _extClearMode = _extLaSetMode = false;
        if (_extActive && _extPage === 'positions') refreshExtPositions();
    }
    document.querySelectorAll('.run-btn').forEach(b => b.classList.toggle('run-on', on));
    refreshCamBtnLabels();
}

function toggleRun(i) {
    const cs = camSt[i];
    if (!cs.connected) { toast(camName(i) + ' is offline'); return; }
    // Stop is STOP_RUN, as on the PC app.  Not a zero jog: that is also the
    // PC's speed announcement and this page's own safety stop on every screen
    // change, so the mount no longer reads one as anybody taking over.
    if (camRunning(i)) { wsSend(buildPkt(i, CMD_STOP_RUN, null)); return; }
    if (cs.runFlags === null) {
        // No byte [10]: this mount's firmware predates runs a phone can start
        // and follow.  Said, rather than started blind.
        toast(camName(i) + ': update this mount\'s firmware to run it from here');
        return;
    }
    if (camIsLookAt(i)) {
        let subj = cs.activeLaSubject;
        for (let s = 0; subj < 0 && s < 8; s++)
            if (cs.slotOccupied & (1 << s)) subj = s;
        if (subj < 0) { toast(camName(i) + ': store a subject to run between'); return; }
        wsSend(mkStartLookAtMove(i, subj, 0, cs.activeSlPreset || 2, true));
        return;
    }
    let stored = 0;
    for (let s = 0; s < NUM_SLOTS; s++) if (cs.slotOccupied & (1 << s)) stored++;
    if (stored < 2) { toast(camName(i) + ': store two or more positions to run'); return; }
    wsSend(buildPkt(i, CMD_START_RUN, null));
    // Nothing shown yet: the button changes when the mount says it is running.
}

// ============================================================
//  Move — the GC screen's jog controls, in a closable popup
// ============================================================
// The GC screen leaves out the faders and the stick, because a pad does their
// job.  This puts them back for the moment the pad is not to hand, on the
// selected camera, through the same jog path as the landscape screen, with that
// camera's focus button up and to the right of the stick.  Closing it lets go
// of anything held, which stops the mount.
let _moveOpen = false;
let mvHslZoom = null, mvHslSlider = null, mvJoy = null;
const MV_FOCUS = 56 + 12;       // #mv-focus and one gap, when focus buttons show

function moveTitle() {
    document.getElementById('move-title').textContent = 'Move — ' + camName(selCam);
}
function openMove() {
    _moveOpen = true;
    moveTitle();
    document.getElementById('move-sheet').classList.add('show');
    requestAnimationFrame(sizeMoveControls);
}
function closeMove() {
    if (!_moveOpen) return;
    [mvHslZoom, mvHslSlider, mvJoy].forEach(w => w && w.cancel && w.cancel());
    _stopJogLoop();
    _moveOpen = false;
    document.getElementById('move-sheet').classList.remove('show');
}
function sizeMoveControls() {
    const body = document.getElementById('move-body');
    if (!_moveOpen || !body || !body.offsetParent) return;
    const w    = body.clientWidth - 28;          // inside .move-body's padding
    const h    = body.clientHeight - 20;
    const tall = h > w;
    body.classList.toggle('tall', tall);
    // Side by side, each half; stacked, the full width, and the stick has what
    // the two faders, their labels and the focus button leave of the height.
    // The focus button sits above the stick either way.
    const fb   = focusBtnsOn ? MV_FOCUS : 0;
    const colW = tall ? w : w / 2 - 12;
    const slW  = Math.max(120, Math.min(colW, 380));
    const slH  = tall ? 56 : Math.max(40, Math.min(70, Math.floor((h - 60) / 2)));
    const joy  = Math.max(100, tall ? Math.min(w, h - 2 * slH - 80 - fb, 320)
                                    : Math.min(colW, h - fb, 320));
    if (mvHslZoom)   mvHslZoom.resize(slW, slH);
    if (mvHslSlider) mvHslSlider.resize(slW, slH);
    if (mvJoy)       mvJoy.resize(joy);
    // Its room: stacked, a margin between the faders and the stick.  Side by
    // side the stick is centred, level with the faders — and only where that
    // leaves too little above it is its column padded at the top, so a short
    // screen gives up as little of the stick as it can.
    const col = document.getElementById('mv-joy').parentElement;
    col.style.marginTop  = tall && fb ? fb + 'px' : '';
    col.style.paddingTop = !tall && fb ? Math.max(0, 2 * fb - (h - joy)) + 'px' : '';
    if (fb && mvJoy) placeMoveFocus(body, tall);
}

// The focus button, up and to the right of the stick — where the operator put
// it, 2026-10-01, phone and iPad alike: its right edge on the right edge of the
// stick's square, its middle halfway down the clear space above the stick's
// ring (from the top of the panel's body side by side; from the slider
// stacked).  Out of the flow, so it moves nothing else.
function placeMoveFocus(body, tall) {
    const btn = document.getElementById('mv-focus');
    const col = btn.parentElement;
    const cv   = document.getElementById('mv-joy').getBoundingClientRect();
    const box  = col.getBoundingClientRect();
    const ring = cv.top + cv.height / 2 - mvJoy._R();
    const room = tall ? document.querySelector('#move-body .move-faders').getBoundingClientRect().bottom
                      : body.getBoundingClientRect().top + parseFloat(getComputedStyle(body).paddingTop);
    btn.style.right = (box.right - cv.right) + 'px';
    btn.style.top   = ((room + ring) / 2 - btn.offsetHeight / 2 - box.top) + 'px';
}

// ============================================================
//  Camera control — the panel
// ============================================================
// Everyday: one row per camera, the PC app's Camera Control.  Advanced: the
// full surface for one camera, its Advanced panel.  The panel is a single
// element moved between the phone views' sheet and the Extended Camera page.
let _camMode      = 'every';   // 'every' | 'adv'
let _camSheetOpen = false;

function camPanelShown() {
    return _camSheetOpen || (_extActive && _extPage === 'camera');
}
function openCamSheet() {
    // Let go of any jog first: the sheet covers the sticks, and a captured one
    // would keep driving the mount under it.
    [pHslZoom, pHslSlider, pJoy, hslZoom, hslSlider, joyRight]
        .forEach(w => w && w.cancel && w.cancel());
    _stopJogLoop();
    document.getElementById('cam-sheet-body').appendChild(document.getElementById('cam-panel'));
    _camSheetOpen = true;
    document.getElementById('cam-sheet').classList.add('show');
    camShowMode(_camMode);
}
function closeCamSheet() {
    _camSheetOpen = false;
    document.getElementById('cam-sheet').classList.remove('show');
}
function camShowMode(mode) {
    _camMode = mode;
    document.getElementById('camc-every').hidden = (mode !== 'every');
    document.getElementById('camc-adv').hidden   = (mode !== 'adv');
    const t = document.getElementById('cam-sheet-title');
    if (t) t.textContent = (mode === 'adv') ? 'Camera control — Advanced' : 'Camera control';
    if (mode === 'every') camRefreshRows();
    else { advPaintPicker(); advRefreshLink(); advShowKnown(); advResizeWheels(); }
}
// Something changed for this camera: its link, or a report.
function camChanged(m) {
    refreshFocusBtns();
    if (!camPanelShown()) return;
    if (_camMode === 'every') camRefreshRow(m);
    else if (m === _advCam) { advRefreshLink(); advShowKnown(); }
}

// ---- everyday rows ----
const CAM_STATE_TEXT = {
    ready:    ['camera ready',      'ok'],
    off:      ['camera off',        'bad'],
    // Grey, not red: a mount without a camera is most of a rig, not a fault.
    unpaired: ['no camera paired',  ''],
    nobuild:  ['no camera support', ''],
    nomount:  ['mount offline',     ''],
    checking: ['checking camera…',  ''],
};

function _stepHtml(id, caption) {
    return '<div class="camc-step" id="' + id + '">'
         + '<button class="camc-sb" data-d="-1" aria-label="' + caption + ' down">&minus;</button>'
         + '<div class="camc-sv"><small>' + caption + '</small><b>—</b></div>'
         + '<button class="camc-sb" data-d="1" aria-label="' + caption + ' up">+</button></div>';
}

function buildCamRows() {
    const box = document.getElementById('camc-rows');
    box.innerHTML = '';
    noCams(box);
    for (const m of shownCams()) {
        const row = document.createElement('div');
        row.className = 'camc-row';
        row.dataset.air = m;
        row.style.setProperty('--acc', camAccent(m));
        row.innerHTML =
            '<div class="camc-id"><span class="camc-name" id="camc-nm-' + m + '">'
          +   escHtml(camName(m)) + '</span>'
          +   '<span class="camc-state" id="camc-st-' + m + '">—</span></div>'
          + '<button class="camc-btn blue camc-af" id="camc-af-' + m + '">Auto Focus</button>'
          + '<div class="camc-steps">'
          +   _stepHtml('camc-iso-' + m, 'ISO') + _stepHtml('camc-wb-' + m, 'WB')
          + '</div>'
          + '<button class="camc-btn camc-rec" id="camc-rec-' + m + '">Record</button>';
        box.appendChild(row);

        const af = row.querySelector('.camc-af');
        af.addEventListener('click', () => {
            if (camLinkState(m) !== 'ready') return;
            camSend(m, bmdAutofocus());
            af.classList.add('fired');
            clearTimeout(af._flashT);
            af._flashT = setTimeout(() => af.classList.remove('fired'), 400);
        });
        // Steps send and stop.  The number does NOT move until the camera
        // reports the change; if it never does, the display is right and the
        // command was not applied — the useful thing to see.
        row.querySelectorAll('#camc-iso-' + m + ' .camc-sb').forEach(b =>
            b.addEventListener('click', () => {
                const nxt = stepIn(ISO_STEPS, camCtl[m].heard.iso, parseInt(b.dataset.d, 10));
                if (nxt !== null) camSend(m, bmdIso(nxt), {iso: nxt});
            }));
        row.querySelectorAll('#camc-wb-' + m + ' .camc-sb').forEach(b =>
            b.addEventListener('click', () => {
                const h = camCtl[m].heard;
                const nxt = stepIn(WB_STEPS, h.white_balance, parseInt(b.dataset.d, 10));
                if (nxt === null) return;
                // Tint travels in the same command: resend the camera's own,
                // so a temperature step does not zero it.
                const tint = (h.tint === undefined) ? 0 : h.tint;
                camSend(m, bmdWhiteBalance(nxt, tint), {white_balance: nxt, tint: tint});
            }));
        row.querySelector('.camc-rec').addEventListener('click', () => {
            if (camLinkState(m) !== 'ready') return;
            camSend(m, bmdTransport(camCtl[m].heard.recording ? 0 : 2));
        });
    }
}

function camRefreshRow(m) {
    const stEl = document.getElementById('camc-st-' + m);
    if (!stEl) return;
    const st = camLinkState(m), ready = (st === 'ready'), h = camCtl[m].heard;
    stEl.textContent = CAM_STATE_TEXT[st][0];
    stEl.className = 'camc-state' + (CAM_STATE_TEXT[st][1] ? ' ' + CAM_STATE_TEXT[st][1] : '');
    document.getElementById('camc-af-' + m).disabled = !ready;
    // Disabled until the camera has said where it is: a stepper with no
    // starting point would have to invent one and then fight the camera.
    [['iso', h.iso, ''], ['wb', h.white_balance, 'K']].forEach(([k, v, unit]) => {
        const box = document.getElementById('camc-' + k + '-' + m);
        const known = (v !== undefined && v !== null);
        box.querySelector('b').textContent = known ? v + unit : '—';
        box.querySelectorAll('.camc-sb').forEach(b => { b.disabled = !(ready && known); });
    });
    // The camera's REPORTED transport, never what was asked for: red and
    // reading Stop means that camera is rolling.
    const rec = document.getElementById('camc-rec-' + m), r = h.recording;
    rec.disabled = !(ready && r !== undefined);
    rec.textContent = r ? 'Stop' : 'Record';
    rec.classList.toggle('rolling', !!r);
}
function camRefreshRows() { shownCams().forEach(camRefreshRow); }

// ---- advanced: the full surface for one camera ----
// Commands go as a control is used; there is no Apply, because with no
// acknowledgement an Apply would offer a confidence the system cannot give.
// Sliders send on release (the change event) while the number follows the
// finger; a tap on the groove sends at once.
let _advCam = selCam;
let _advTouched = {};          // control -> when the operator last moved it
let _advIrisSeeded = false;
let _advIrisDown = false, _advZoomDown = false;
let _advIsoList = ISO_STEPS.slice();
const _advFStop  = {}, _advZoomMm = {};
for (let i = 0; i <= NUM_MOUNTS; i++) {
    _advFStop[i]  = new Confirmed(true);    // the camera reports normalised iris
    _advZoomMm[i] = new Confirmed(false);   // it never reports normalised zoom
}
// How long a control stays the operator's after they last moved it.  Reports
// lag what was just sent, so applying them mid-gesture drags the value back.
const ADV_HOLD_MS = 800;
function advTouch(key) { _advTouched[key] = performance.now(); }
function advHeld(key, el) {
    if (el && document.activeElement === el) return true;   // typing in it
    const t = _advTouched[key];
    return t !== undefined && performance.now() - t < ADV_HOLD_MS;
}
function _el(id) { return document.getElementById(id); }

// The three columns, as the reference panel groups them: each wheel keeps its
// two sliders beneath it.  span = offset at the rim, centre = the parameter's
// neutral, lo/hi = its legal range.  Gain's neutral is ONE — a multiplier —
// and a zero-centred gain wheel would send a black picture at rest.
const CC_COLS = [
    {title: 'Lift',  key: 'lift',    send: bmdLift,  span: 0.5, centre: 0, lo: -2, hi: 2,
     sliders: [['Contrast', 0, 2, 1, 100, 'pct'], ['Pivot', 0, 1, 0.5, 100, 'two']]},
    {title: 'Gamma', key: 'gamma',   send: bmdGamma, span: 1.0, centre: 0, lo: -4, hi: 4,
     sliders: [['Saturation', 0, 2, 1, 100, 'pct'], ['Lum Mix', 0, 1, 1, 100, 'pct']]},
    {title: 'Gain',  key: 'gain_cc', send: bmdGain,  span: 1.0, centre: 1, lo: 0, hi: 16,
     sliders: [['Hue', -1, 1, 0, 100, 'deg'], ['Tint', -50, 50, 0, 1, 'whole']]},
];
// Readouts follow the reference: position across the range for most, the wire
// value for Pivot, a whole number for Tint.
const CC_FMT = {
    pct:   (v, f) => Math.round(f * 100) + '%',
    two:   (v, f) => v.toFixed(2),
    deg:   (v, f) => Math.round(f * 360) + '°',
    whole: (v, f) => v.toFixed(0),
};
const _advWheels = [];     // {spec, wheel, host, lastSent, timer}
const _advSliders = {};    // name -> {el, out, lo, hi, init, scale, fmt}

function _rangeFill(el) {
    const lo = +el.min, hi = +el.max;
    el.style.setProperty('--fill', (hi > lo ? (el.value - lo) / (hi - lo) * 100 : 0) + '%');
}

// The camera picker, in the same colours as the CAM buttons.
function buildCamPicker() {
    const pick = _el('camc-pick');
    pick.innerHTML = '';
    for (const m of shownCams()) {
        const b = document.createElement('button');
        b.textContent = camName(m);
        b.dataset.cam = b.dataset.air = m;
        b.style.background = camBg(m);
        b.style.color = camAccent(m);
        b.addEventListener('click', () => advSelect(m));
        pick.appendChild(b);
    }
}

function buildCamAdvanced() {
    buildCamPicker();
    advFillIso();
    const iso = _el('camc-iso');
    iso.addEventListener('change', () => {
        advTouch('iso');
        const v = parseInt(iso.value, 10);
        camSend(_advCam, bmdIso(v), {iso: v});
    });
    const isoStep = d => {
        const i = _advIsoList.indexOf(parseInt(iso.value, 10)), j = Math.max(0, Math.min(_advIsoList.length - 1, i + d));
        if (i < 0 || j === i) return;
        iso.value = _advIsoList[j];
        advTouch('iso');
        camSend(_advCam, bmdIso(_advIsoList[j]), {iso: _advIsoList[j]});
    };
    holdRepeat(_el('camc-iso-dn'), () => isoStep(-1));
    holdRepeat(_el('camc-iso-up'), () => isoStep(1));

    const shut = _el('camc-shut');
    SHUTTERS.forEach(s => {
        const o = document.createElement('option');
        o.value = s; o.textContent = '1/' + s;
        shut.appendChild(o);
    });
    shut.value = 50;
    shut.addEventListener('change', () => {
        advTouch('shutter_speed');
        const v = parseInt(shut.value, 10);
        camSend(_advCam, bmdShutterSpeed(v), {shutter_speed: v});
    });

    // Balance: type a temperature (sent on Enter or when the box is left, never
    // per keystroke — typing 6500 would otherwise send 6, 65 and 650 first) or
    // step it by 50 K.  Tint travels in the same command.
    const wb = _el('camc-wb');
    wb.addEventListener('change', () => { advTouch('white_balance'); advSendWb(); });
    const wbStep = d => {
        wb.value = Math.max(2500, Math.min(10000, (parseInt(wb.value, 10) || 5600) + d * 50));
        advTouch('white_balance');
        advSendWb();
    };
    holdRepeat(_el('camc-wb-dn'), () => wbStep(-1));
    holdRepeat(_el('camc-wb-up'), () => wbStep(1));
    _el('camc-awb').addEventListener('click', () => camSend(_advCam, bmdAutoWb()));
    _el('camc-rwb').addEventListener('click', () => camSend(_advCam, bmdRestoreAutoWb()));

    // Lens.  Iris drives the NORMALISED aperture, which this camera accepts and
    // reports; the readout shows the camera's f-number once it is confirmed.
    [['camc-iris', v => { _advFStop[_advCam].markSent(v); camSend(_advCam, bmdIris(v), {iris: v}); },
      down => { _advIrisDown = down; }],
     ['camc-zoom', v => { _advZoomMm[_advCam].markSent(); camSend(_advCam, bmdZoomNorm(v), {zoom: v}); },
      down => { _advZoomDown = down; }],
     ['camc-focus', v => camSend(_advCam, bmdFocus(v), {focus: v}), null],
    ].forEach(([id, send, setDown]) => {
        const el = _el(id), key = id.slice(5);
        el.addEventListener('input', () => { advTouch(key); _rangeFill(el); advRefreshReadouts(); });
        el.addEventListener('change', () => {
            if (setDown) setDown(false);
            advTouch(key);
            send(parseInt(el.value, 10) / 100);
            advRefreshReadouts();
        });
        if (setDown) {
            el.addEventListener('pointerdown', () => { setDown(true); advRefreshReadouts(); });
            ['pointerup', 'pointercancel'].forEach(t => el.addEventListener(t, () => {
                setDown(false); advRefreshReadouts(); }));
        }
    });
    _el('camc-aaf').addEventListener('click', () => camSend(_advCam, bmdAutofocus()));
    _el('camc-aai').addEventListener('click', () => camSend(_advCam, bmdAutoIris()));

    // Colour correction
    const cols = _el('camc-cc-cols'), wsel = _el('camc-wsel');
    CC_COLS.forEach((spec, wi) => {
        const col = document.createElement('div');
        col.className = 'camc-cc-col';
        const host = document.createElement('div');
        host.className = 'camc-wheel' + (wi === 0 ? ' on' : '');
        host.innerHTML = '<div class="camc-wt"><span>' + spec.title + '</span>'
            + '<button class="camc-wreset" title="Reset ' + spec.title + '"'
            + ' aria-label="Reset ' + spec.title + '">&#8634;</button></div><canvas></canvas>';
        col.appendChild(host);
        const W = {spec: spec, host: host, lastSent: 0, timer: null, sentVals: null};
        W.wheel = new CcWheel(host.querySelector('canvas'), spec, final => advWheelChanged(W, final));
        host.querySelector('.camc-wreset').addEventListener('click', () => W.wheel.reset());
        _advWheels.push(W);
        spec.sliders.forEach(s => col.appendChild(advSliderCell.apply(null, s)));
        cols.appendChild(col);

        // Phone only: which wheel is showing.
        const sb = document.createElement('button');
        sb.textContent = spec.title;
        sb.className = (wi === 0) ? 'on' : '';
        sb.addEventListener('click', () => {
            wsel.querySelectorAll('button').forEach((x, xi) => x.classList.toggle('on', xi === wi));
            _advWheels.forEach((x, xi) => x.host.classList.toggle('on', xi === wi));
            advResizeWheels();
        });
        wsel.appendChild(sb);
    });
    _el('camc-reset-all').addEventListener('click', advResetAll);

    if (window.ResizeObserver) {
        const ro = new ResizeObserver(() => advResizeWheels());
        _advWheels.forEach(W => ro.observe(W.host));
    }
    window.addEventListener('resize', advResizeWheels);
    advRefreshReadouts();
}

// Press and hold keeps stepping, as the PC panel's − / + do.
function holdRepeat(btn, fn) {
    let t = null;
    const stop = () => { clearTimeout(t); clearInterval(t); t = null; };
    btn.addEventListener('pointerdown', e => {
        e.preventDefault();
        stop();
        fn();
        t = setTimeout(() => { t = setInterval(fn, 120); }, 400);
    });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach(ev => btn.addEventListener(ev, stop));
    // A pointer press has already stepped on pointerdown, and its click follows
    // with detail >= 1; only a keyboard click (detail 0) still needs a step.
    btn.addEventListener('click', e => { if (e.detail === 0) fn(); });
}

function advSliderCell(name, lo, hi, init, scale, fmt) {
    const cell = document.createElement('div');
    cell.className = 'camc-sl';
    cell.innerHTML = '<div class="camc-sl-head"><span>' + name + '</span><b></b></div>'
        + '<input class="camc-range" type="range">';
    const el = cell.querySelector('input'), out = cell.querySelector('b');
    el.min = Math.round(lo * scale); el.max = Math.round(hi * scale); el.step = 1;
    el.value = Math.round(init * scale);
    el.setAttribute('aria-label', name);
    const S = {el: el, out: out, lo: lo, hi: hi, init: init, scale: scale, fmt: CC_FMT[fmt]};
    _advSliders[name] = S;
    el.addEventListener('input', () => { advTouch('sl:' + name); advSliderText(S); });
    el.addEventListener('change', () => { advTouch('sl:' + name); advSliderText(S); advSendSlider(name); });
    advSliderText(S);
    return cell;
}
function advSliderText(S) {
    const v = S.el.value / S.scale;
    S.out.textContent = S.fmt(v, S.hi > S.lo ? (v - S.lo) / (S.hi - S.lo) : 0);
    _rangeFill(S.el);
}
function _slv(name) { return _advSliders[name].el.value / _advSliders[name].scale; }
function advSendSlider(name) {
    const m = _advCam;
    if (name === 'Contrast' || name === 'Pivot') {
        const pv = _slv('Pivot'), adj = _slv('Contrast');
        camSend(m, bmdContrast(pv, adj), {contrast: [pv, adj]});
    } else if (name === 'Saturation' || name === 'Hue') {
        const hu = _slv('Hue'), sa = _slv('Saturation');
        camSend(m, bmdHueSat(hu, sa), {hue_sat: [hu, sa]});
    } else if (name === 'Lum Mix') {
        const v = _slv('Lum Mix');
        camSend(m, bmdLumaMix(v), {luma_mix: v});
    } else if (name === 'Tint') {
        advSendWb();
    }
}
function advSendWb() {
    const wb = _el('camc-wb');
    const k = Math.max(2500, Math.min(10000, parseInt(wb.value, 10) || 5600));
    wb.value = k;
    const tint = Math.round(_slv('Tint'));
    camSend(_advCam, bmdWhiteBalance(k, tint), {white_balance: k, tint: tint});
}

// A wheel sends while it is dragged, so the picture follows the finger — but at
// most every 100 ms rather than per pointer event, and always once more with
// the value it is let go at.
function advWheelChanged(W, final) {
    advTouch(W.spec.key);
    const now = performance.now();
    const due = final || (now - W.lastSent >= 100);
    if (!due) {
        if (!W.timer) W.timer = setTimeout(() => { W.timer = null; advWheelChanged(W, true); },
                                           100 - (now - W.lastSent));
        return;
    }
    clearTimeout(W.timer); W.timer = null;
    const v = W.wheel.values();
    if (W.sentVals && v.every((x, i) => x === W.sentVals[i])) return;   // nothing new
    W.lastSent = now;
    W.sentVals = v;
    const o = {}; o[W.spec.key] = v;
    camSend(_advCam, W.spec.send(v[0], v[1], v[2], v[3]), o);
}

function advResetAll() {
    // Every correction back to neutral, at the camera and here.  The camera
    // resets all of them; the ones remembered as sent go too, or the panel would
    // reopen showing the old grade.
    _advWheels.forEach(W => {
        const c = W.spec.centre;
        W.wheel.setValues(c, c, c, c);
        W.sentVals = [c, c, c, c];
    });
    CC_COLS.forEach(col => col.sliders.forEach(([name]) => {
        if (name === 'Tint') return;            // white balance, not the grade
        const S = _advSliders[name];
        S.el.value = Math.round(S.init * S.scale);
        advSliderText(S);
    }));
    const c = camCtl[_advCam];
    ['lift', 'gamma', 'gain_cc', 'offset', 'contrast', 'luma_mix', 'hue_sat'].forEach(k => {
        delete c.sent[k]; delete c.sentAt[k]; delete c.heard[k]; delete c.heardAt[k];
    });
    camSend(_advCam, bmdCcReset());
}

function advFillIso() {
    const iso = _el('camc-iso'), cur = iso.value;
    iso.innerHTML = '';
    _advIsoList.forEach(v => {
        const o = document.createElement('option');
        o.value = v; o.textContent = v;
        iso.appendChild(o);
    });
    iso.value = cur || 400;
}
// Show exactly what the camera reported, learning a stop not in the list: its
// series is finer than the stops offered (it has reported both 1250 and 1600),
// and ignoring one made the panel look as if it had missed the change.
function advSetIso(v) {
    if (_advIsoList.indexOf(v) < 0) {
        _advIsoList.push(v);
        _advIsoList.sort((a, b) => a - b);
        advFillIso();
    }
    _el('camc-iso').value = v;
}

function advSelect(m) {
    _advCam = m;
    _advTouched = {};           // a hold belongs to the camera it was made on
    _advIrisSeeded = false;     // take the iris from this camera, once
    // Start from neutral, then lay on whatever is known about THIS camera — so
    // nothing carries over from the one shown before.
    _el('camc-iso').value = 400;
    _el('camc-shut').value = 50;
    _el('camc-wb').value = 5600;
    _el('camc-iris').value = 50;
    _el('camc-zoom').value = 0;
    _el('camc-focus').value = 50;
    _advWheels.forEach(W => {
        const c = W.spec.centre;
        W.wheel.setValues(c, c, c, c);
        W.sentVals = null;
    });
    for (const name in _advSliders) {
        const S = _advSliders[name];
        S.el.value = Math.round(S.init * S.scale);
        advSliderText(S);
    }
    advPaintPicker();
    advRefreshLink();
    advShowKnown();
}
function advPaintPicker() {
    _el('camc-pick').querySelectorAll('button').forEach(b => {
        const m = parseInt(b.dataset.cam, 10);
        b.style.borderColor = (m === _advCam) ? camAccent(m) : '#333';
    });
}
const ADV_LINK_TEXT = {
    ready:    'camera ready',
    off:      'camera off, asleep, or out of range',
    unpaired: 'no camera paired to this mount',
    nobuild:  'no camera support on this mount — reflash it',
    nomount:  'mount offline',
    checking: 'checking the camera link…',
};
function advRefreshLink() {
    const st = camLinkState(_advCam), el = _el('camc-link');
    el.textContent = camName(_advCam) + ': ' + ADV_LINK_TEXT[st];
    el.className = 'camc-link' + (st === 'ready' ? ' ok' : '');
}

// Everything known about this camera, onto the controls — on opening, on a
// camera change and on each report.  A control the operator has a hand on is
// left alone (advHeld).
function advShowKnown() {
    const m = _advCam, known = camKnown(m), said = camCtl[m].heard, at = camCtl[m].heardAt;
    const setRange = (id, key, v) => {
        const el = _el(id);
        if (!advHeld(key)) { el.value = Math.round(v); _rangeFill(el); }
    };
    if (known.white_balance !== undefined && !advHeld('white_balance', _el('camc-wb')))
        _el('camc-wb').value = known.white_balance;
    if (known.tint !== undefined && !advHeld('sl:Tint')) {
        _advSliders['Tint'].el.value = known.tint;
        advSliderText(_advSliders['Tint']);
    }
    // The camera's own f-number and focal length, each held back until it is
    // known to describe the position now set — see Confirmed.
    if (said.iris !== undefined)    _advFStop[m].noteSetting(said.iris, at.iris || 0);
    if (said.f_stop !== undefined)  _advFStop[m].offer(said.f_stop, at.f_stop || 0);
    if (said.zoom_mm !== undefined) _advZoomMm[m].offer(said.zoom_mm, at.zoom_mm || 0);
    if (known.iso !== undefined && !advHeld('iso')) advSetIso(known.iso);
    _advWheels.forEach(W => {
        const v = known[W.spec.key];
        if (v && v.length === 4 && !advHeld(W.spec.key) && !W.wheel.drag)
            W.wheel.setValues(v[0], v[1], v[2], v[3]);
    });
    const setSl = (name, v) => {
        const S = _advSliders[name];
        if (!advHeld('sl:' + name)) { S.el.value = Math.round(v * S.scale); advSliderText(S); }
    };
    if (known.contrast) { setSl('Pivot', known.contrast[0]); setSl('Contrast', known.contrast[1]); }
    if (known.hue_sat)  { setSl('Hue', known.hue_sat[0]);    setSl('Saturation', known.hue_sat[1]); }
    if (known.luma_mix !== undefined) setSl('Lum Mix', known.luma_mix);
    if (known.zoom !== undefined)  setRange('camc-zoom', 'zoom', known.zoom * 100);
    if (known.focus !== undefined) setRange('camc-focus', 'focus', known.focus * 100);
    // Iris NOT on every report: the camera answers 0.798 for a slider set to 80,
    // so writing it back nudged the control each time it spoke.  But ONCE, on
    // opening or changing camera, the camera's position is exactly what to show
    // — the alternative opened at 50% against a lens that was shut.
    if (!_advIrisSeeded) {
        const seed = (said.iris !== undefined) ? said.iris : camCtl[m].sent.iris;
        if (seed !== undefined) {
            _advIrisSeeded = true;
            _el('camc-iris').value = Math.round(seed * 100);
        }
    }
    if (known.shutter_speed !== undefined && SHUTTERS.indexOf(known.shutter_speed) >= 0
            && !advHeld('shutter_speed'))
        _el('camc-shut').value = known.shutter_speed;
    advRefreshReadouts();
}
function advRefreshReadouts() {
    const iris = _el('camc-iris'), zoom = _el('camc-zoom'), focus = _el('camc-focus');
    [iris, zoom, focus].forEach(_rangeFill);
    // The percentage is the handle's own position, live from the first pixel;
    // the f-number and focal length are the CAMERA's, once confirmed for the
    // position now set.  Until then the percentage is at least true.
    const fs = _advFStop[_advCam], zm = _advZoomMm[_advCam];
    _el('camc-iris-v').textContent = (_advIrisDown || !fs.confirmed)
        ? iris.value + '%' : 'f/' + fs.value;
    _el('camc-zoom-v').textContent = (_advZoomDown || !zm.confirmed)
        ? zoom.value + '%' : zm.value + ' mm';
    _el('camc-focus-v').textContent = focus.value + '%';
}
function advResizeWheels() {
    _advWheels.forEach(W => W.wheel.resize());
}

// ---- the colour wheel ----
// ColourWheel (pc_app/ui/widgets/colour_wheel.py) on a canvas.  Drag the puck:
// angle picks a hue, distance how much of it.  The master (Y) has its own strip
// below, as on the ATEM panel.  The four numbers are the wire values — exactly
// what is sent — never a prettified version of them.
const WHEEL_FOOT = 44;     // master strip and numbers, below the ring
class CcWheel {
    constructor(cv, spec, onChange) {
        this.cv = cv;
        this.ctx = cv.getContext('2d');
        this.span = spec.span; this.centre = spec.centre;
        this.lo = spec.lo; this.hi = spec.hi;
        this.r = this.g = this.b = this.y = spec.centre;
        this.onChange = onChange;           // (final) => ...
        this.w = 0; this.h = 0;
        this.drag = false; this.onStrip = false;
        cv.addEventListener('pointerdown', e => {
            e.preventDefault();
            try { cv.setPointerCapture(e.pointerId); } catch (_) {}
            this.drag = true;
            // Strip or wheel is decided at the press and kept for the drag, so
            // a puck pulled down past the ring does not jump onto the strip.
            this.onStrip = this._pos(e)[1] >= this.stripTop() - 4;
            this.apply(e);
        });
        cv.addEventListener('pointermove', e => { if (this.drag) this.apply(e); });
        const end = () => { if (!this.drag) return; this.drag = false; this.onChange(true); };
        cv.addEventListener('pointerup', end);
        cv.addEventListener('pointercancel', end);
        cv.addEventListener('dblclick', () => this.reset());   // as the PC wheel
    }
    values() { return [this.r, this.g, this.b, this.y]; }
    setValues(r, g, b, y) { this.r = r; this.g = g; this.b = b; this.y = y; this.draw(); }
    reset() {
        const c = this.centre;
        this.setValues(c, c, c, c);
        this.onChange(true);
    }
    clamp(v) { return Math.max(this.lo, Math.min(this.hi, v)); }
    _pos(e) {
        const rc = this.cv.getBoundingClientRect();
        return [e.clientX - rc.left, e.clientY - rc.top];
    }
    resize() {
        const w = this.cv.clientWidth;
        if (!w || w === this.w) return;
        const dpr = window.devicePixelRatio || 1;
        this.w = w; this.h = w + WHEEL_FOOT;
        this.cv.style.height = this.h + 'px';
        this.cv.width = Math.round(w * dpr); this.cv.height = Math.round(this.h * dpr);
        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        this.draw();
    }
    ring() {
        const d = Math.max(20, Math.min(this.w, this.h - WHEEL_FOOT) - 8);
        return [this.w / 2, 4 + d / 2, d / 2];
    }
    stripTop() { const [, cy, rad] = this.ring(); return Math.floor(cy + rad + 6); }
    puck() {
        const [cx, cy, rad] = this.ring(), hm = hueMag(this.r, this.g, this.b, this.centre);
        if (hm[1] < 1e-6) return [cx, cy];
        const rr = Math.min(1, hm[1] / Math.max(1e-6, this.span)) * rad * 0.86, a = wheelAngle(hm[0]);
        return [cx + rr * Math.cos(a), cy + rr * Math.sin(a)];
    }
    apply(e) {
        const [x, y] = this._pos(e), [cx, cy, rad] = this.ring();
        if (this.onStrip) {
            const frac = Math.max(0, Math.min(1, (x - 8) / Math.max(1, this.w - 16)));
            this.y = this.clamp(this.centre + (frac - 0.5) * 2 * this.span);
        } else {
            const dx = x - cx, dy = y - cy, lim = rad * 0.86;
            const mag = Math.min(Math.hypot(dx, dy), lim) / Math.max(1e-6, lim) * this.span;
            const off = hueToOffsets(wheelHue(dx, dy), mag);
            // Offsets ride on the neutral: zero for lift and gamma, ONE for gain.
            this.r = this.clamp(this.centre + off[0]);
            this.g = this.clamp(this.centre + off[1]);
            this.b = this.clamp(this.centre + off[2]);
        }
        this.draw();
        this.onChange(false);
    }
    draw() {
        const c = this.ctx, w = this.w;
        if (!w) return;
        c.clearRect(0, 0, w, this.h);
        const [cx, cy, rad] = this.ring();
        // Hue ring, painted in the same direction wheelHue reads it.
        const N = 120;
        c.lineWidth = 9;
        for (let i = 0; i < N; i++) {
            const t0 = i / N, t1 = (i + 1) / N, rgb = hsvToRgb((t0 + t1) / 2, 0.55, 0.95);
            c.strokeStyle = 'rgb(' + rgb.map(v => Math.round(v * 255)).join(',') + ')';
            c.beginPath();
            c.arc(cx, cy, rad - 5, wheelAngle(t0), wheelAngle(t1) - 0.01, true);
            c.stroke();
        }
        c.fillStyle = '#1c1e21';
        c.beginPath(); c.arc(cx, cy, rad - 10, 0, 2 * Math.PI); c.fill();
        c.strokeStyle = '#464a50'; c.lineWidth = 1;
        c.beginPath();
        c.moveTo(cx - rad + 12, Math.round(cy) + 0.5); c.lineTo(cx + rad - 12, Math.round(cy) + 0.5);
        c.moveTo(Math.round(cx) + 0.5, cy - rad + 12); c.lineTo(Math.round(cx) + 0.5, cy + rad - 12);
        c.stroke();
        const [px, py] = this.puck();
        c.beginPath(); c.arc(px, py, 8, 0, 2 * Math.PI);
        c.fillStyle = '#d2d6dc'; c.fill();
        c.lineWidth = 2; c.strokeStyle = '#141619'; c.stroke();
        // Master strip, tucked under the ring
        const y0 = this.stripTop();
        c.lineWidth = 1; c.strokeStyle = '#5a5f66';
        c.strokeRect(8.5, y0 + 0.5, w - 17, 12);
        const frac = Math.max(0, Math.min(1, 0.5 + (this.y - this.centre) / (2 * Math.max(1e-6, this.span))));
        c.fillStyle = '#d2d6dc';
        c.fillRect(Math.round(8 + frac * (w - 16)) - 2, y0 - 2, 4, 16);
        // Y, R, G, B as sent
        c.font = '600 12px system-ui,sans-serif';
        c.textAlign = 'center'; c.textBaseline = 'middle';
        [['#e6e8ec', this.y], ['#e06c6c', this.r], ['#78c878', this.g], ['#6e96eb', this.b]]
            .forEach(([col, v], i) => {
                c.fillStyle = col;
                c.fillText((v >= 0 ? '+' : '') + v.toFixed(2), w / 4 * (i + 0.5), y0 + 12 + 14);
            });
    }
}

// ============================================================
//  Init
// ============================================================
let joyRight = null;
let hslSlider = null, hslZoom = null;
let arcPT = null, arcSZ = null;
let pJoy = null;
let pHslSlider = null, pHslZoom = null;

window.addEventListener('DOMContentLoaded', () => {
    CAM_BARS.forEach(makeCamBtns);
    buildPosGrid();
    refreshPosGrid();
    refreshCamBtns();

    document.getElementById('btn-set').addEventListener('click', doSetClick);
    document.getElementById('gc-set').addEventListener('click', doSetClick);
    document.getElementById('btn-edit').addEventListener('click',
        () => setUiMode(uiMode === 'edit' ? 'move' : 'edit'));
    document.getElementById('btn-edit-ext').addEventListener('click',
        () => setUiMode(uiMode === 'edit' ? 'move' : 'edit'));
    document.getElementById('btn-clear-p').addEventListener('click',
        () => setUiMode(uiMode === 'clear' ? 'move' : 'clear'));
    // The E-STOP goes out as the finger comes down, not when it lifts: somebody in a hurry
    // may well hold on to it.  A click with no press before it comes from a keyboard.
    ['btn-estop-p', 'btn-estop-l', 'gc-estop', 'btn-estop-ext'].forEach(id => {
        const b = document.getElementById(id), stop = () => wsSend(mkEStop(0x00));
        b.addEventListener('pointerdown', stop);
        b.addEventListener('click', e => { if (e.detail === 0) stop(); });
    });
    // ---- Game-controller view ----
    document.getElementById('gc-clear').addEventListener('click',
        () => setUiMode(uiMode === 'clear' ? 'move' : 'clear'));
    document.getElementById('btn-to-gc-l').addEventListener('click',
        () => setGcView(true));
    document.getElementById('gc-exit').addEventListener('click',
        () => setGcView(false));

    document.getElementById('calib-cancel-btn').addEventListener('click', () => {
        const cs = camSt[selCam];
        wsSend(mkAddSubjectAbort(selCam));
        cs.calibPhase     = 0;
        cs.calibSubjectId = -1;
        hideCalibSheet();
        refreshPosGrid();   // disarms SET button
    });

    // Fullscreen button — hide on platforms that don't support the API (iOS Safari)
    const fsBtn = document.getElementById('btn-fs');
    if (document.documentElement.requestFullscreen || document.documentElement.webkitRequestFullscreen) {
        fsBtn.addEventListener('click', toggleFullscreen);
    } else {
        fsBtn.style.display = 'none';
    }

    // Landscape arc indicators — must be created before setPreset() is called below
    arcPT = new ArcPreset('pt-arc', 'pt', true);   // right panel: fills right→left
    arcSZ = new ArcPreset('sz-arc', 'sz', false);  // left panel:  fills left→right
    // Portrait speed dials
    dialPT = new SpeedDial('dial-pt', 'pt');
    dialSZ = new SpeedDial('dial-sz', 'sz');
    gcDialPT = new SpeedDial('gc-dial-pt', 'pt');
    gcDialSZ = new SpeedDial('gc-dial-sz', 'sz');
    showSelPresets();   // off: nothing has been heard yet

    function _anyActive() {
        return (hslZoom && hslZoom.active) ||
               (hslSlider && hslSlider.active) ||
               (joyRight && joyRight.active) ||
               (pHslZoom && pHslZoom.active) ||
               (pHslSlider && pHslSlider.active) ||
               (pJoy && pJoy.active) ||
               (extHslZoom && extHslZoom.active) ||
               (extHslSlider && extHslSlider.active) ||
               (extJoy && extJoy.active) ||
               (extPosHslZoom && extPosHslZoom.active) ||
               (extPosHslSlider && extPosHslSlider.active) ||
               (extPosJoy && extPosJoy.active) ||
               (mvHslZoom && mvHslZoom.active) ||
               (mvHslSlider && mvHslSlider.active) ||
               (mvJoy && mvJoy.active);
    }
    hslZoom   = new HSlider('hsl-zoom',   v => {
        _jl.y = v;  // right = zoom in = positive
        if (_curView !== 'landscape') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    hslSlider = new HSlider('hsl-slider', v => {
        _jl.x = v;  // right = slider right = positive
        if (_curView !== 'landscape') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    joyRight = new Joystick('joy-right', (x,y) => {
        _jr.x=x; _jr.y=y;
        if (_curView !== 'landscape') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    pHslZoom   = new HSlider('p-hsl-zoom', v => {
        _jl.y = v;
        if (_curView !== 'portrait') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    pHslSlider = new HSlider('p-hsl-slider', v => {
        _jl.x = v;
        if (_curView !== 'portrait') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    pJoy = new Joystick('p-joy', (x,y) => {
        _jr.x=x; _jr.y=y;
        if (_curView !== 'portrait') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    // The Move popup's own set, live only while it is open.
    mvHslZoom = new HSlider('mv-hsl-zoom', v => {
        _jl.y = v;
        if (!_moveOpen) return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    mvHslSlider = new HSlider('mv-hsl-slider', v => {
        _jl.x = v;
        if (!_moveOpen) return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    mvJoy = new Joystick('mv-joy', (x, y) => {
        _jr.x = x; _jr.y = y;
        if (!_moveOpen) return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });

    // ---- Home Zoom, Home Slider, Ref 0/0 ----
    document.getElementById('home-zm').addEventListener('click',  () => findHome(_homeCam, AXIS_ZOOM));
    document.getElementById('home-sl').addEventListener('click',  () => findHome(_homeCam, AXIS_SLIDER));
    document.getElementById('home-ref').addEventListener('click', () => setRefHere(_homeCam));
    // A press beside it closes it, and does nothing else.  What a tap lands on, a touch screen
    // may decide only when the finger is lifted, and by then the page is itself again: so the
    // click of that press is dropped.
    let beside = false;
    document.addEventListener('pointerdown', e => {
        beside = false;
        if (!_homeCam || document.getElementById('home-pop').contains(e.target)) return;
        closeHome();
        beside = !e.target.closest('button');     // an E-STOP's, another camera's: theirs
    }, true);
    document.addEventListener('click', e => {
        if (beside) { e.stopPropagation(); e.preventDefault(); }
        beside = false;
    }, true);

    checkOrientation();
    window.addEventListener('resize', () => {
        closeHome();                     // the button it stands by has moved
        if (_moveOpen) sizeMoveControls();
        if (_extActive) {
            if (_extPage === 'positions') sizeExtPosControls();
            else sizeExtControls();
        } else if (_gcMode) {
            // GC view is CSS-driven (fixed-size dials, CSS grid) — nothing to size.
        } else {
            checkOrientation();
            if (_curView === 'landscape') sizeJoysticks();
            else                          sizePortraitControls();
        }
    });

    // ---- Extended view: build DOM structures ----
    buildExtPositionsTable();
    buildExtConfig();
    buildLocBox();
    document.querySelectorAll('.place').forEach(el =>
        el.addEventListener('click', () => { if (el.classList.contains('pick')) openPlaces(); }));
    document.getElementById('ext-place').addEventListener('click', openPlaces);
    document.getElementById('place-sheet').addEventListener('click', e => {
        if (e.target === e.currentTarget && locs[myLoc]) closePlaces();     // beside the card
    });
    document.querySelectorAll('#cfg-pages button').forEach(b =>
        b.addEventListener('click', () => showCfgSub(b.dataset.sub)));

    // ---- Camera control ----
    buildCamRows();
    buildCamAdvanced();
    wireFocusBtn(document.getElementById('p-focus'));
    wireFocusBtn(document.getElementById('l-focus'));
    wireFocusBtn(document.getElementById('mv-focus'));
    const focusOpt = document.getElementById('camc-focus-opt');
    focusOpt.classList.toggle('on', focusBtnsOn);
    focusOpt.addEventListener('click', () => setFocusBtns(!focusBtnsOn));
    ['btn-cam-p', 'btn-cam-l', 'gc-cam'].forEach(id =>
        document.getElementById(id).addEventListener('click', openCamSheet));
    document.getElementById('cam-sheet-done').addEventListener('click', closeCamSheet);
    document.getElementById('camc-open-adv').addEventListener('click', () => {
        advSelect(selCam);          // the camera being driven, not always Cam 1
        camShowMode('adv');
    });
    document.getElementById('camc-back').addEventListener('click', () => camShowMode('every'));
    refreshFocusBtns();
    // Reports and health redraw the panel as they arrive; this catches a mount
    // coming or going, which neither announces.
    setInterval(() => {
        if (!camPanelShown()) return;
        if (_camMode === 'every') camRefreshRows();
        else advRefreshLink();
    }, 1000);

    // Positions-page speed dials
    extPosDialPT = new SpeedDial('ext-pos-dial-pt', 'pt');
    extPosDialSZ = new SpeedDial('ext-pos-dial-sz', 'sz');

    // Positions-page joystick & sliders
    extPosHslZoom = new HSlider('ext-pos-hsl-zoom', v => {
        _jl.y = v;
        if (_curView !== 'extended') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    extPosHslSlider = new HSlider('ext-pos-hsl-slider', v => {
        _jl.x = v;
        if (_curView !== 'extended') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });
    extPosJoy = new Joystick('ext-pos-joy', (x, y) => {
        _jr.x = x; _jr.y = y;
        if (_curView !== 'extended') return;
        if (_anyActive()) _startJogLoop(); else _stopJogLoop();
    });

    // Positions-page SET / CLEAR buttons — operate on all selected cam+slot pairs
    document.getElementById('ext-pos-set-btn').addEventListener('click', () => {
        const cs = camSt[selCam];
        const la = camIsLookAt(selCam);
        _extClearMode = false;  // SET disarms CLEAR
        if (_runMode) setRunMode(false);   // ...and Run
        if (la && cs.calibPhase === CP_WAIT_SET_B) {
            wsSend(mkAddSubjectSetB(selCam));
            _extLaSetMode = false;
        } else if (la && cs.connected) {
            _extLaSetMode = !_extLaSetMode;
            _extSetMode = false;
        } else {
            _extSetMode = !_extSetMode;
            _extLaSetMode = false;
        }
        refreshExtPositions();
    });
    document.getElementById('ext-pos-clear-btn').addEventListener('click', () => {
        _extSetMode = false;    // CLEAR disarms SET
        _extLaSetMode = false;
        if (_runMode) setRunMode(false);   // ...and Run
        _extClearMode = !_extClearMode;
        refreshExtPositions();
    });

    // ---- Run and Move ----
    ['btn-run-p', 'gc-run', 'ext-pos-run-btn'].forEach(id =>
        document.getElementById(id).addEventListener('click', () => setRunMode(!_runMode)));
    document.getElementById('gc-move').addEventListener('click', openMove);
    document.getElementById('move-close').addEventListener('click', closeMove);
    document.getElementById('move-sheet').addEventListener('click', e => {
        if (e.target === e.currentTarget) closeMove();   // a tap outside the card
    });

    // ---- Extended view: button wiring ----
    document.getElementById('btn-ext-to-mobile').addEventListener('click',
        () => setExtView(false));
    document.getElementById('btn-ext-gc').addEventListener('click',
        () => setExtGc(!_extGc));
    setExtGc(_loadExtGcPref());
    document.getElementById('btn-to-ext-p').addEventListener('click',
        () => setExtView(true));
    document.getElementById('btn-to-ext-l').addEventListener('click',
        () => setExtView(true));
    document.querySelectorAll('.ext-tab').forEach(tab =>
        tab.addEventListener('click', () => showExtPage(tab.dataset.page)));
    document.getElementById('pair-replace-btn').addEventListener('click',
        () => { if (pairConflict) pairDecide(pairConflict.cam, 1); });
    document.getElementById('pair-ignore-btn').addEventListener('click',
        () => { if (pairConflict) pairDecide(pairConflict.cam, 0); });

    // ---- Extended view: auto-activate if pref says so ----
    // Small delay ensures checkOrientation() runs first and portrait/landscape
    // views are fully initialised before we hide them.
    if (_loadExtPref()) setTimeout(() => setExtView(true), 60);

    wsConnect();
});
</script>
</body>
</html>
)rawhtml";
