# The tracker's detector files

The tracker fetches nothing from anywhere but its own site, so the person
detector it runs (RTMO) and the runtime that runs it (ONNX Runtime Web) are
here, with their licences. Every file is exactly as its source published it.
When the files were added, on 2026-12-20, each was checked against what its
source publishes about it: jsDelivr's SHA-256 for the runtime, Hugging Face's
for the models, and GitHub's record of the release for the licence texts.
`tools/test_multicam_web.py` checks every row below against the files.

| File | Bytes | SHA-256 | From |
|---|---|---|---|
| `onnxruntime-web-1.31.1/ort.webgpu.min.mjs` | 70742 | `329cd956772397a1aedd668e911195d39afefb182f6fc14aafa4f08ac8d8f379` | https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort.webgpu.min.mjs |
| `onnxruntime-web-1.31.1/ort-wasm-simd-threaded.asyncify.mjs` | 53457 | `59cf781530e1a16df2a291d78798e3ec1152467edaec402d6f9599d85047c302` | https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort-wasm-simd-threaded.asyncify.mjs |
| `onnxruntime-web-1.31.1/ort-wasm-simd-threaded.asyncify.wasm` | 28747738 | `ca319e9539cd0f1e291cf56074760121eaf39650f5dbf84b6e52c07f4b2944ec` | https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort-wasm-simd-threaded.asyncify.wasm |
| `onnxruntime-web-1.31.1/LICENSE` | 1073 | `2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c` | https://raw.githubusercontent.com/microsoft/onnxruntime/v1.31.1/LICENSE |
| `onnxruntime-web-1.31.1/ThirdPartyNotices.txt` | 338088 | `143764b952fdb1a7c69ce653bfba74a7744d6a8a573bfb73e235fba356c83de3` | https://raw.githubusercontent.com/microsoft/onnxruntime/v1.31.1/ThirdPartyNotices.txt |
| `rtmo-s-d8c5261/model_fp16.onnx` | 19865885 | `09a407264bc4e544c9d84b8b7d7255c6095351316a1bdf1a55ec758ee2ca774d` | https://huggingface.co/Xenova/RTMO-s/resolve/d8c526187f341d287753831c9c8b1ecc4855bba1/onnx/model_fp16.onnx |
| `rtmo-s-d8c5261/model.onnx` | 39636400 | `1cd6a3517658903233e9ccb78666554862f57f0944b6886e2048093594aef4e7` | https://huggingface.co/Xenova/RTMO-s/resolve/d8c526187f341d287753831c9c8b1ecc4855bba1/onnx/model.onnx |
| `rtmo-s-d8c5261/LICENSE` | 11400 | `aa2c6f3408169b96e5547c875deb481c91502514c1885fa0acb4b596c8909cb9` | https://raw.githubusercontent.com/open-mmlab/mmpose/v1.3.2/LICENSE |
| `rtmo-t-f29d13c/model_fp16.onnx` | 13727824 | `4aaa6e7313525c5cbc0b82e09dd2bdfd894a1162f889f1f7b05a8592006e829a` | https://huggingface.co/Xenova/RTMO-t/resolve/f29d13ce5ee291fbe505e9d06a049992f05699dc/onnx/model_fp16.onnx |
| `rtmo-t-f29d13c/model.onnx` | 27360569 | `cb54dd042bf997df86d938721c94238940f2bff98ba8d2ccc834430de5c65c13` | https://huggingface.co/Xenova/RTMO-t/resolve/f29d13ce5ee291fbe505e9d06a049992f05699dc/onnx/model.onnx |
| `rtmo-t-f29d13c/LICENSE` | 11400 | `aa2c6f3408169b96e5547c875deb481c91502514c1885fa0acb4b596c8909cb9` | https://raw.githubusercontent.com/open-mmlab/mmpose/v1.3.2/LICENSE |

`model_fp16.onnx` is the half-precision model the page uses where the graphics
chip has half-precision maths; `model.onnx` is the full-precision one for
everywhere else (and for browsers without WebGPU).

## Licences

- **ONNX Runtime Web** 1.31.1, copyright Microsoft Corporation, under the MIT
  licence (`onnxruntime-web-1.31.1/LICENSE`). The components built into it are
  listed in `ThirdPartyNotices.txt`, from the same release.
- **RTMO-s and RTMO-t**: OpenMMLab's RTMO pose models, from their MMPose
  project, as ONNX files by Xenova on Hugging Face, under the Apache License
  2.0, as the model pages declare at the revisions above. `LICENSE` in each
  folder is MMPose's own (release v1.3.2), with OpenMMLab's copyright; MMPose
  has no NOTICE file.

## Changing one

Each folder is named for its exact version (the runtime's version number, the
first seven characters of the model's revision), because browsers keep these
files by their address: a changed file needs a new address. So a new version
goes into a new folder, with its rows here and `detect.js` pointed at it
(`ORT_VERSION`, or the model's `dir` in `MODELS`); then the old folder can go.
The tests check that every file here has its row, every row its file, and
that each source names an exact version.
