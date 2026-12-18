"""One heavy model at a time.

Demucs, DrumSep / MelBand, DeFormer and CLAP each want a few GB. On a 16 GB Mac running two at
once is where things swap, so every one of them takes this lock: a labeling job asked for while a
split is running simply waits for the split to finish, then runs.
"""
import threading

LOCK = threading.RLock()     # re-entrant: the instrument split runs inside the stem split's turn
