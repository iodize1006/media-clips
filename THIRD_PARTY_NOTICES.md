# Third-party notices

Media Clips is licensed under the GNU Affero General Public License v3.0 (see `LICENSE`). The container image also includes, or downloads, the software and models below, each under its own licence. Thanks to everyone who made them.

Sources: the Debian packages' sources are at [sources.debian.org](https://sources.debian.org) and, for older versions, [snapshot.debian.org](https://snapshot.debian.org); the Python packages' sources are on [PyPI](https://pypi.org) and in each project's repository. Each package's full licence text is in the image (`/usr/share/doc/<package>/copyright` for Debian packages, the `*.dist-info` folders for Python packages).

## Programs and system libraries (Debian packages)

| Component | Licence | Used for |
|---|---|---|
| [FFmpeg](https://ffmpeg.org) (`ffmpeg`) | GPL-2.0-or-later (this build) | Cutting, encoding, previews, GIFs |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (`tesseract-ocr`) | Apache-2.0 | Reading image subtitles |
| Intel Media Driver (`intel-media-va-driver-non-free`) | MIT, with binary-only GPU kernels (Debian non-free) | Intel hardware encoding |
| Intel oneVPL GPU runtime (`libmfx-gen1.2`) | MIT | Intel Quick Sync |
| Mesa VA-API drivers (`mesa-va-drivers`) | MIT, with parts under Apache-2.0, BSD, BSL-1.0, Khronos, SGI-B-2.0, MLAA and GPL-2 (Debian's copyright file for the whole Mesa source) | AMD hardware decoding and encoding |
| `vainfo` (libva-utils) | MIT | Checking the GPU at start |
| Fontconfig | MIT-style (HPND) | Fonts for subtitle burn-in |
| DejaVu fonts (`fonts-dejavu-core`) | Bitstream Vera licence and public domain | Fallback font for burn-in |
| Noto Sans CJK (`fonts-noto-cjk`) | SIL Open Font License 1.1 | Chinese, Japanese and Korean text in burn-in, GIF captions and attribution |
| Loma (`fonts-tlwg-loma-otf`) | GPL-2.0-or-later with the font exception | Thai text in the same places |

The base image is [`python:3.12-slim`](https://hub.docker.com/_/python) (Debian), with the Python Software Foundation License for Python and the licences of the Debian packages it contains.

## Fonts in this repository

| Font | Licence | Used for |
|---|---|---|
| [Anton](https://github.com/googlefonts/AntonFont) (`fonts/Anton-Regular.ttf`) | SIL Open Font License 1.1 (`fonts/OFL.txt`) | GIF captions, and the page's caption preview |

## Models

| Model | Licence | Where it comes from |
|---|---|---|
| Tesseract `tessdata_best` English | Apache-2.0 | [tesseract-ocr/tessdata_best](https://github.com/tesseract-ocr/tessdata_best), in the image |
| OpenAI Whisper `small.en`, CTranslate2 conversion by SYSTRAN | MIT | [Systran/faster-whisper-small.en](https://huggingface.co/Systran/faster-whisper-small.en), downloaded only when Match subtitles to audio is turned on |
| Silero VAD | MIT | [snakers4/silero-vad](https://github.com/snakers4/silero-vad), included in faster-whisper |

## Python packages

| Package | Licence |
|---|---|
| [FastAPI](https://github.com/fastapi/fastapi), annotated-doc | MIT |
| [Starlette](https://github.com/Kludex/starlette) | BSD-3-Clause |
| [Uvicorn](https://github.com/encode/uvicorn), h11, click | BSD-3-Clause / MIT / BSD-3-Clause |
| [Pydantic](https://github.com/pydantic/pydantic), pydantic-core, annotated-types, typing-inspection | MIT |
| [Pillow](https://python-pillow.org) | MIT-CMU (bundles FreeType (FTL), HarfBuzz (MIT), FriBiDi (LGPL-2.1+), libimagequant (GPL-3.0+), libjpeg-turbo (IJG, BSD-3), libtiff, libwebp (BSD-3), libavif (BSD-2), OpenJPEG (BSD-2), Little CMS (MIT), zlib (Zlib), libxcb (X11)) |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | MIT |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2) | MIT (bundles GNU libgomp: GPL-3.0 with the GCC Runtime Library Exception) |
| [PyAV](https://github.com/PyAV-Org/PyAV) (`av`) | BSD-3-Clause (bundles FFmpeg libraries (LGPL-3.0+ build), libx264 and libx265 (GPL-2.0+), dav1d (BSD-2), libvpx (BSD-3), Opus (BSD-3), SVT-AV1 (BSD-3-Clause-Clear), libvmaf (BSD-2-Clause-Patent), GnuTLS, Nettle, GMP, libunistring (LGPL), libvpl (MIT), libdrm, libxcb (MIT/X11), ALSA lib (LGPL-2.1+)) |
| [ONNX Runtime](https://onnxruntime.ai) | MIT |
| [NumPy](https://numpy.org) | BSD-3-Clause and others (bundles OpenBLAS: BSD-3-Clause) |
| [tokenizers](https://github.com/huggingface/tokenizers), [huggingface_hub](https://github.com/huggingface/huggingface_hub), hf-xet | Apache-2.0 |
| httpx2, httpcore2, idna, fsspec, protobuf | BSD-3-Clause |
| anyio, filelock, PyYAML, truststore | MIT |
| flatbuffers, opentelemetry-api | Apache-2.0 |
| packaging | Apache-2.0 or BSD-2-Clause |
| tqdm | MPL-2.0 and MIT |
| typing_extensions | PSF-2.0 |

The Rust packages built into `hf-xet`, `tokenizers` and `pydantic-core` are listed with their licences (MIT, Apache-2.0, BSD, ISC, Zlib, Unicode-3.0, MPL-2.0) in each package's `*.dist-info/sboms` file.

## Services it talks to (not included)

Plex Media Server and Tautulli are required and run separately; neither is part of this project.
