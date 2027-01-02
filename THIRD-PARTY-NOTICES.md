# Third-party notices

Every model, wheel, font and binary ClipGrid ships or downloads, with its licence and
obligations. Keep this in sync when adding a dependency: the CI licence gate
(`scripts/check_licences.py`) rejects forbidden licences, and `tests/test_compliance.py`
checks that each direct dependency is listed here.

`Modified` matters for CC-BY-4.0: models re-packaged for `sherpa-onnx` are modifications
and must indicate that changes were made.

## Python dependencies

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | <https://github.com/pyca/cryptography> | attribution, licence text | no |
| fastapi | 0.168.4 | MIT | <https://github.com/fastapi/fastapi> | copyright notice | no |
| httpx | 0.28.1 | BSD-3-Clause | <https://github.com/encode/httpx> | copyright notice | no |
| keyring | 25.7.0 | MIT | <https://github.com/jaraco/keyring> | copyright notice | no |
| numpy | 2.2.6 | BSD-3-Clause | <https://github.com/numpy/numpy> | copyright notice | no |
| onnxruntime | 1.32.0 | MIT | <https://github.com/microsoft/onnxruntime> | copyright notice | no |
| opencv-python-headless | 4.12.0.88 | Apache-2.0 | <https://github.com/opencv/opencv-python> | NOTICE, attribution | no |
| pillow | 13.0.0 | MIT-CMU | <https://github.com/python-pillow/Pillow> | copyright notice | no |
| psycopg | 3.3.10 | LGPL-3.0-only | <https://github.com/psycopg/psycopg> | LGPL: user must be able to relink; do not bundle into a binary | no |
| psycopg-binary | 3.3.10 | LGPL-3.0-only | <https://github.com/psycopg/psycopg> | as above | no |
| pydantic | 2.14.3 | MIT | <https://github.com/pydantic/pydantic> | copyright notice | no |
| pyjwt | 2.15.1 | MIT | <https://github.com/jpadilla/pyjwt> | copyright notice | no |
| python-multipart | 0.0.37 | Apache-2.0 | <https://github.com/Kludex/python-multipart> | NOTICE, attribution | no |
| sherpa-onnx | 2.0.1 | Apache-2.0 | <https://github.com/k2-fsa/sherpa-onnx> | NOTICE, attribution | no |
| soundfile | 0.14.0 | BSD-3-Clause | <https://github.com/bastibe/python-soundfile> | copyright notice | no |
| SQLAlchemy | 2.1.9 | MIT | <https://github.com/sqlalchemy/sqlalchemy> | copyright notice | no |
| uvicorn | 0.58.0 | BSD-3-Clause | <https://github.com/encode/uvicorn> | copyright notice | no |
| websockets | 13.1 | BSD-3-Clause | <https://github.com/python-websockets/websockets> | copyright notice | no |
| yt-dlp | 2026.12.12 | Unlicense | <https://github.com/yt-dlp/yt-dlp> | none | no |

Development tools (not shipped): bandit Apache-2.0, mypy MIT, pip-audit Apache-2.0,
playwright Apache-2.0, pytest MIT, pyyaml MIT, ruff MIT.

Optional NLE interop dependency (`[interop]` extra in `pyproject.toml`):

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| opentimelineio | 0.17.0 | Apache-2.0 | <https://github.com/AcademySoftwareFoundation/OpenTimelineIO> | NOTICE, attribution | no |
| otio-fcp-adapter | >=0.1,<1 | Apache-2.0 | <https://github.com/OpenTimelineIO/otio-fcp-adapter> | NOTICE, attribution | no |
| otio-fcpx-xml-adapter | >=0.1,<1 | Apache-2.0 | <https://github.com/OpenTimelineIO/otio-fcpx-xml-adapter> | NOTICE, attribution | no |

## JavaScript dependencies (`ui/`)

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| hls.js | 1.7.4 | Apache-2.0 | <https://github.com/video-dev/hls.js> | NOTICE, attribution | no |
| lucide-react | 1.92.0 | ISC | <https://github.com/lucide-icons/lucide> | copyright notice | no |
| react / react-dom | 19.3.1 | MIT | <https://github.com/facebook/react> | copyright notice | no |
| react-router-dom | 7.18.6 | MIT | <https://github.com/remix-run/react-router> | copyright notice | no |
| zod | 4.6.7 | MIT | <https://github.com/colinhacks/zod> | copyright notice | no |

Build/test tooling (not shipped): tailwindcss and @tailwindcss/vite MIT, @testing-library/*MIT,
@types/* MIT, @vitejs/plugin-react MIT, jsdom MIT, oxlint MIT, typescript Apache-2.0,
vite MIT, vitest MIT.

## Speech models (downloaded at runtime, `app/fetch_model.py`)

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| Parakeet TDT 0.6b v2 (English) | int8 | CC-BY-4.0 | <https://huggingface.co/nvidia> | attribution, licence link, indicate changes | yes (re-packaged for sherpa-onnx) |
| FastConformer Arabic | int8 | CC-BY-4.0 | <https://huggingface.co/nvidia> | as above | yes |
| IndicConformer Hindi | int8 | MIT | <https://huggingface.co/ai4bharat> | copyright notice | yes |
| IndicConformer Urdu | int8 | MIT | <https://huggingface.co/ai4bharat> | copyright notice | yes |
| IndicConformer Nepali | int8 | MIT | <https://huggingface.co/ai4bharat> | copyright notice | yes |

## Audio event model (downloaded at runtime, `app/fetch_model.py`)

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| YAMNet (audio event classifier, ONNX) | onnx export | Apache-2.0 | <https://huggingface.co/zeropointnine/yamnet-onnx> | NOTICE, attribution; model card declares Apache-2.0 | no (converted export) |

## Fonts (`app/fonts/`)

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| Anton | Regular | OFL-1.1 | <https://fonts.google.com/specimen/Anton> | keep OFL text, Reserved Font Name | no |
| Archivo Black | Regular | OFL-1.1 | <https://fonts.google.com/specimen/Archivo+Black> | as above | no |
| Poppins | ExtraBold | OFL-1.1 | <https://fonts.google.com/specimen/Poppins> | as above | no |

The OFL text for each font is bundled beside it in `app/fonts/`.

## Binaries

| Component | Version | Licence | Source | Obligation | Modified |
| --- | --- | --- | --- | --- | --- |
| FFmpeg | system build | LGPL-2.1-or-later or GPL-2.0-or-later by build | <https://ffmpeg.org> | never ship a GPL build; see `docs/FORBIDDEN-DEPENDENCIES.md` | no |
