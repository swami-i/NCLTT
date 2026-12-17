# Double-click this file to start NCLTT-dev (runs without a console window).
# If it's already running, this just opens the window again.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ncltt

ncltt.main()
