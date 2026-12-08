FRAME ATLAS — RUNNING ON YOUR OWN COMPUTERS
==========================================

What lives where (Google Drive > Frame Atlas):
  App/            the program (same copy for Mac and PC)
  Library Data/   library.db  = your library (tags, decks, thumbnails...)
                  frame-atlas.env = your keys (Google, Gemini). Keep private.
                  library-backup-*.db.gz = older backups
  Inspiration Images/  your photos (unchanged)

OPEN
  Mac: double-click "Frame Atlas" on the Desktop.
  PC:  double-click "Start Frame Atlas (Windows).bat" in Frame Atlas\App
       (or your desktop shortcut to it).
  Your browser opens at http://localhost:8080. No password, no extra window.
  If you closed the tab, just open Frame Atlas again.

QUIT
  Click "Quit" at the bottom left inside Frame Atlas. It saves your library to
  Drive and tells you when it's done. (It also saves every 10 minutes.)
  Closing only the browser tab leaves it running in the background.

SWITCHING COMPUTERS
  1. Quit on the first computer and let Google Drive finish syncing.
  2. Open on the other computer. If it still sees the first one as open, it asks
     before opening. Say yes only if you're sure the first one is closed.
  Never use both at the same time.

IF SOMETHING GOES WRONG
  A pop-up shows the reason. The logs are in your home folder:
  FrameAtlas/launcher.log and FrameAtlas/frame-atlas.log. Older backups are in Library Data.

FIRST TIME ON THE PC
  Install Python 3.12 from python.org (tick "Add python.exe to PATH").
  Install Google Drive for desktop and sign in. Then double-click the .bat.
  The first launch takes a few minutes to set itself up.
