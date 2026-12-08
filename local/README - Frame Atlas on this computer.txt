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
  A window opens, then your browser at http://localhost:8080 — no password needed.

QUIT
  Go back to that window and press Enter. It saves the library to Drive.
  (It also saves by itself every 10 minutes.)

SWITCHING COMPUTERS
  1. Quit on the first computer (press Enter) and let Google Drive finish syncing.
  2. Open on the other computer. If it still sees the first one as open, it warns
     you; type OPEN only if you're sure the first computer is closed.
  Never use both at the same time.

IF SOMETHING GOES WRONG
  The window shows the reason. The full log is in your home folder:
  FrameAtlas/frame-atlas.log. Older backups are in Library Data.

FIRST TIME ON THE PC
  Install Python 3.12 from python.org (tick "Add python.exe to PATH").
  Install Google Drive for desktop and sign in. Then double-click the .bat.
  The first launch takes a few minutes to set itself up.
