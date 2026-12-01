"""Write LF copies of litellm's tiktoken files, from FOLDER, its
litellm_core_utils/tokenizers, into the folder COPIES:

    python .github/windows/lf_tokenizers.py FOLDER COPIES

litellm's win_amd64 wheel (1.109.0) ships them with CRLF line ends, which fail
tiktoken's hash check, so tiktoken would download each again from
openaipublic.blob.core.windows.net the first time it counts tokens. With
CUSTOM_TIKTOKEN_CACHE_DIR naming COPIES, litellm has tiktoken read the copies instead.
"""

import re
import sys
from pathlib import Path

# tiktoken names each file it caches by the SHA-1 of its URL.
TIKTOKEN_FILE = re.compile("[0-9a-f]{40}")
CRLF, LF = b"\r\n", b"\n"

folder, copies = Path(sys.argv[1]), Path(sys.argv[2])
copies.mkdir(parents=True, exist_ok=True)
for file in sorted(folder.iterdir()):
    if TIKTOKEN_FILE.fullmatch(file.name):
        shipped = file.read_bytes()
        (copies / file.name).write_bytes(shipped.replace(CRLF, LF))
        print(f"{copies / file.name}: {shipped.count(CRLF)} CRLF line ends made LF")
