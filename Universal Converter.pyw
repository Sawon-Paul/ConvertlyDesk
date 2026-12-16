"""Double-click this file to open Universal Converter (no console window).
Files dragged onto this file's icon are added to the list."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from uniconv.launch import main  # noqa: E402

main()
