"""The catalogs, one module per language: CATALOG (key -> text) and REVIEW, who checked it.

English is the source. A translation stays REVIEW = "machine" until a person who speaks the
language has read it on screen; then it names them and the date. i18n.py imports only the
language in use (and English, the fallback), so a start never pays for the others.
"""
