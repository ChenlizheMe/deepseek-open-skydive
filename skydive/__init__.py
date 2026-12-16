"""DeepSeek Open Skydive."""

import sys

if sys.platform == "win32":
    import ctypes

    # Conda can resolve icuuc.dll to an incompatible private build before Qt starts.
    # Load the Windows ICU API from System32, without modifying the user's PATH.
    _icu = ctypes.WinDLL("icuuc.dll", winmode=0x00000800)
