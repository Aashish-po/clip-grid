# Forbidden dependencies

Packages, models and binaries that must never enter ClipGrid's dependency graph, and
what to use instead. `scripts/check_licences.py` enforces this in CI (`.github/workflows/licence.yml`). If you believe a row is wrong, change this file and the
allow/deny lists together, with the licence evidence in the PR.

| Forbidden | Licence | Why forbidden | Approved alternative |
| --- | --- | --- | --- |
| `torchaudio` MMS_FA aligner weights | **CC-BY-NC-4.0** | Non-commercial licence poisons the whole distribution. | Word timings already come from `sherpa-onnx` token timestamps (`app/transcribe.py` yields `{"w","s","e"}`): **no aligner is needed at all**. |
| YOLOv8 / Ultralytics | **AGPL-3.0** | Network-copyleft: hosted use would force source disclosure. | RTMDet / RTMPose (Apache-2.0), or the existing OpenCV-based detection. |
| GPL ffmpeg builds (`--enable-gpl`, `libx264`) | **GPL-2.0+** | Redistribution triggers source-offer obligations. | LGPL ffmpeg build (NVENC is LGPL-compatible), or invoke a system ffmpeg. |
| Any `CC-BY-NC-*` model or dataset | NC | Non-commercial only. | Find a permissive equivalent or build it. |
| Copyleft Python/JS dependencies (GPL, AGPL, SSPL) | GPL/AGPL/SSPL | Licence contamination of the distributed app. | A permissive equivalent. |
| `psycopg` binary wheels in a *distributed* build | **LGPL-3.0-only** | Linked into the process; LGPL needs relinking rights for the user. | Fine as a dependency the user installs (current setup); do not bundle it into a shipped binary without reviewing LGPL obligations. |

`LGPL-*` and `MPL-2.0` dependencies are not forbidden but are reviewed: `psycopg` is the
one known case and is acceptable because it is a normal dependency the operator installs,
not linked into a binary we distribute.
