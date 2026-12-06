"""Export AI4Bharat's Nepali speech model for ClipGrid, or try it on real videos.

This is run once by whoever publishes the Nepali model, not by people using ClipGrid.
ClipGrid itself only downloads the finished archive this makes.

1. Make the model files (needs a separate Python with NVIDIA's NeMo toolkit; Linux or Google Colab is easiest):
       pip install "nemo_toolkit[asr]" onnx onnxruntime
       python tools/export_nepali_model.py export
     This writes sherpa-onnx-nemo-indicconformer-ne-int8/ and its .tar.bz2 archive.

2. Try it on a few videos or audio files (in ClipGrid's own Python, with ffmpeg):
       python tools/export_nepali_model.py try sherpa-onnx-nemo-indicconformer-ne-int8 news.mp4 vlog.mp4 ...
     It prints what it heard, with the time of each word, so you can judge it by eye.

The export uses AI4Bharat's IndicConformer Nepali hybrid CTC/RNNT model, following the sherpa-onnx recipe
for NeMo hybrid transducer models. Only the transducer branch is kept.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from export_indic_model import LANGUAGES, try_files
from export_indic_model import export as export_indic

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


LANG = "ne"
NAME = LANGUAGES[LANG][1]


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="make the Nepali model files and archive")
    e.add_argument("--out", default=NAME)
    t = sub.add_parser("try", help="transcribe some files with the exported model")
    t.add_argument("folder")
    t.add_argument("files", nargs="+")
    a = p.parse_args()
    if a.cmd == "export":
        export_indic(LANG, Path(a.out).resolve())
    else:
        try_files(Path(a.folder).resolve(), a.files)


if __name__ == "__main__":
    main()
