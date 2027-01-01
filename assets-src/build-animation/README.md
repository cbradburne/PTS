# The 3D build graphic

The moving pictures on [How the boards go together](../../docs/manual/wiring.html): every board,
every wire, and where each board sits. The page draws them live. This folder holds what they are
made from, and the script that turns them into video clips.

## The video clips

```sh
node assets-src/build-animation/render.mjs                    # every chapter, 4K at 50 fps
node assets-src/build-animation/render.mjs wired display      # only these
node assets-src/build-animation/render.mjs --no-names mount   # without the parts' names
node assets-src/build-animation/render.mjs --stills           # the still pictures in the manual
```

They go into `build-video/` in the project, which git ignores, one file per chapter and
`pts-build.mp4` with all of them. The other options are at the top of the script. It needs Google
Chrome, ffmpeg and Node 22 or later.

The clips have the parts' names in the picture, but not the sentences under it: those are on the
page, and in the video you say them yourself.

## Where things are

| File | What it is |
|---|---|
| `docs/assets/build3d/boards.js` | The boards, leads and plugs, to scale, in millimetres |
| `docs/assets/build3d/scenes.js` | The chapters: what moves when, the camera, the names, the sentences |
| `docs/assets/build3d/engine.js` | Draws it (WebGL 2, no library) |
| `docs/assets/build3d/player.js`, `player.css` | The player on the page |
| `docs/assets/build3d/cases.js` | Made by `cases.mjs`: the see-through printed parts |
| `docs/assets/build3d/pictures.js` | Made by `pictures.py`: the circuit board and the screens |

After a change to a chapter, make its still picture and its clip again.

**The circuit board** is drawn from its own fabrication files, the `PTS_4_PCB_*.zip` in the
project's folder. After a new version of the board:

```sh
python3 assets-src/build-animation/pictures.py docs/assets/build3d/pictures.js
```

The places of its plugs and chips are numbers in `boards.js`.

**The printed parts** come from the STEP files in `Print Files/`, exported as binary STL by a CAD
program and then thinned out. The number behind each file is how far, in millimetres, its surface
may move:

```sh
node assets-src/build-animation/cases.mjs docs/assets/build3d/cases.js \
  console=console.stl:0.12 sat=sat.stl:0.12 satLid=sat_lid.stl:0.12 \
  xiao=xiao1.stl:0.08 xiaoLid=xiao2.stl:0.08 \
  mBase=m_base.stl:1.8 mLower=m_lower.stl:0.5 mYoke=m_upper.stl:0.5 mSideA=m_sideA.stl:0.5 \
  mSideB=m_sideB.stl:0.5 mCover=m_cover.stl:0.5 mFan=m_fan.stl:0.5 mCup=m_oled.stl:0.3 \
  mCam=m_cam.stl:0.5
```

`tools/test_install_docs.py` checks that the pins in the graphic are the ones in the firmware.
