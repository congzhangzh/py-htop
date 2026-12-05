"""The UTF-8 net for the py-htop processes the tests start: they inherit this, so a text open,
read_text or subprocess that leaves out encoding= raises there too."""
import os

os.environ.setdefault("PYTHONWARNDEFAULTENCODING", "1")
os.environ.setdefault("PYTHONWARNINGS", "error::EncodingWarning")
os.environ.setdefault("PYTHONUTF8", "1")
