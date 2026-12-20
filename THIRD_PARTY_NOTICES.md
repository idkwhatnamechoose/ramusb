# Third-party notices

ramusb itself is distributed under the MIT license (see `LICENSE`).

## WinFsp

The Windows backend talks to **WinFsp** (https://winfsp.dev/) through its
public API. WinFsp is a separate project licensed under GPLv3 with a special
exception; it is **not** bundled with ramusb. Install it separately before
using ramusb on Windows. See the WinFsp distribution for its full license.

## winfspy

The Windows executable bundles [winfspy](https://github.com/Scille/winfspy),
MIT licensed:

```
MIT License

Copyright (c) 2024 Scille SAS

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## PyInstaller bootloader

The Windows executable is produced with PyInstaller. Its bootloader is
distributed under GPLv2 with the PyInstaller exception; see
https://pyinstaller.org/ for details.


## Tcl/Tk

The graphical Windows build (`ramusb-gui.exe`) bundles Tcl/Tk through Python's
`tkinter` module. Tcl/Tk is distributed under a BSD-style license by the
Regents of the University of California, Sun Microsystems, Inc., Scriptics
Corporation and other contributors. The full license text is available at
https://www.tcl.tk/software/tcltk/license.html and in the Python distribution.
