"""The UTF-8 net for the py-htop processes the tests start: they inherit this, so a text open,
read_text or subprocess that leaves out encoding= raises there too."""
import os
import sys

os.environ.setdefault("PYTHONWARNDEFAULTENCODING", "1")
os.environ.setdefault("PYTHONWARNINGS", "error::EncodingWarning")
os.environ.setdefault("PYTHONUTF8", "1")

# macOS: the GPU reader calls CoreFoundation, which starts native threads, and the UI tests fork
# a terminal (forkpty warns in a threaded process): the collectors in this process go without it;
# tests/test_gpu.py runs the real reader in a child
if sys.platform == "darwin":
    os.environ.setdefault("PY_HTOP_NO_GPU", "1")
