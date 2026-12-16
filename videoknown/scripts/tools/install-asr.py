"""Explicit, checksum-verified download of the multilingual Base weights."""

import hashlib
import os
import tempfile
from pathlib import Path

import requests

PIN = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
SHA = {
    "config.json": "56A6D8110D311F19C8F0471E562832C7527F146B567275BFCA59FCF7C184DA9A",
    "model.bin": "D01C3014881C9C6F3133C182F3D2887EB6CA1C789A7538C5C007196857A0A6A9",
    "tokenizer.json": "FB7B63191E9BB045082C79FD742A3106A12C99513AB30DF4A0D47FA6CB6FD0AB",
    "vocabulary.txt": "34CE3FE1C5041027B3F8D42912270993F986DBC4BB34CF27F951E34A1E453913",
}


def verify(path, sha):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest().upper() == sha


def main():
    root = (
        Path(os.getenv("VIDEOKNOWN_HOME") or Path(__file__).resolve().parents[2])
        / "models"
        / "faster-whisper-base"
    )
    root.mkdir(parents=True, exist_ok=True)
    for name, sha in SHA.items():
        dest = root / name
        if dest.exists():
            if not verify(dest, sha):
                raise SystemExit(f"{name} does not match the pinned version. Original kept.")
        else:
            url = f"https://huggingface.co/Systran/faster-whisper-base/resolve/{PIN}/{name}"
            with tempfile.TemporaryDirectory(dir=root) as folder:
                path = Path(folder) / name
                try:
                    with (
                        requests.get(url, timeout=(12, 120), stream=True) as resp,
                        path.open("xb") as f,
                    ):
                        resp.raise_for_status()
                        for chunk in resp.iter_content(1024 * 1024):
                            f.write(chunk)
                except requests.RequestException:
                    raise SystemExit(f"Download failed for {name}. Rerun to retry.") from None
                if not verify(path, sha):
                    raise SystemExit(f"SHA-256 mismatch for {name}")
                path.replace(dest)
        print(name, "verified")


if __name__ == "__main__":
    main()
