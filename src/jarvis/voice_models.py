"""Install the two local voices explicitly with python -m jarvis.voice_models."""

from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile

# Fixed upstream revision and digests keep the voice pairs reproducible. The model
# cards, including the dataset attribution, live next to the weights in data/voices.
_REPO = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/"
)
MODELS = {"ru": "ru_RU-dmitri-medium", "en": "en_GB-northern_english_male-medium"}
_FILES = {
    "ru": {
        "-MODEL_CARD": "4da875aca6642bd96f0327705e874cbbcc44bc1790ee1d08b3fc0eb266523e5d",
        ".onnx.json": "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09",
        ".onnx": "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a",
    },
    "en": {
        "-MODEL_CARD": "a27eec63b7d43f040b0a691c15a3d9a2aeceab266768290efcb30584a6af832f",
        ".onnx.json": "0159d481609238e47e31114496d004b86d7b49d1f95a81adfb6e5ff758d99013",
        ".onnx": "41199d55776c142c151e018cf77bea80ca5f01b7b834f81cd781df5b751bf2fb",
    },
}


def _install(url: str, target: Path, digest: str) -> None:
    if target.is_file():
        with target.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                return
    tmp = None
    try:
        with (
            urllib.request.urlopen(url, timeout=60) as response,
            NamedTemporaryFile(dir=target.parent, delete=False) as dest,
        ):
            tmp = Path(dest.name)
            sha = hashlib.sha256()
            while chunk := response.read(131072):
                if dest.tell() + len(chunk) > 65_000_000:
                    raise ValueError(f"Unexpected file size for {target.name}")
                sha.update(chunk)
                dest.write(chunk)
        if sha.hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {target.name}")
        tmp.replace(target)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def install(data_dir: Path) -> None:
    folder = data_dir / "voices"
    folder.mkdir(exist_ok=True, parents=True)
    for lang, name in MODELS.items():
        locale, speaker, quality = name.split("-")
        base = f"{_REPO}{lang}/{locale}/{speaker}/{quality}/"
        for suffix, digest in _FILES[lang].items():
            filename = name + suffix
            url = base + ("MODEL_CARD" if suffix == "-MODEL_CARD" else filename)
            _install(url, folder / filename, digest)
        print(f"{name} OK")


if __name__ == "__main__":
    from jarvis.config import get_settings

    install(get_settings().data_dir)
