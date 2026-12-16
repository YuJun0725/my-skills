"""Opt-in vocabulary setup for offline brief text accounting."""

import os

import tiktoken

from videoknown.core import HOME

os.environ["TIKTOKEN_CACHE_DIR"] = str(HOME / "tools" / "tokenizers")
print(tiktoken.get_encoding("o200k_base").name)
