"""Layout converters: PageContent -> Document model.

tagged.py reads the structure tree; untagged.py works from geometry alone. They share
common.py and headers.py, and never import each other, so tuning one never changes the other.
"""
