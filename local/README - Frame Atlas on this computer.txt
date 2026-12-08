FRAME ATLAS — RUNNING ON YOUR OWN COMPUTERS
==========================================

What lives where (Dropbox > Frame Atlas):
  App/            the program (same copy for Mac and PC)
  Library Data/   library.db  = your library (tags, decks, thumbnails...)
                  frame-atlas.env = your keys. Keep private, never share this folder.
                  photos-folder.txt = tells the app where the photos are
                  library-backup-*.db.gz = older backups
  Inspiration Images/  your photos
                  _Removed = deleted photos and pre-crop originals
                  _Backups = monthly copies of your library

OPEN
  Mac: double-click "Frame Atlas" on the Desktop.
  PC:  double-click "Start Frame Atlas (Windows).bat" in Frame Atlas\App
       (or your desktop shortcut to it).
  Frame Atlas opens in its own window. No password.

QUIT
  Close the window (or press Cmd+Q on the Mac, or click "Quit" inside the app).
  It shows "Saving your library to Dropbox…" and then closes completely.
  (It also saves every 10 minutes while open.)

SWITCHING COMPUTERS
  1. Quit on the first computer and let Dropbox finish syncing.
  2. Open on the other computer. If it still sees the first one as open, it asks
     before opening. Say yes only if you're sure the first one is closed.
  Never use both at the same time.

PHOTOS IN OBSIDIAN
  Open a photo, click "Copy for Obsidian", paste into your note.
  Cropping the photo later updates the note. Deleting it moves the file to
  _Removed and the note keeps showing it. Anyone who has a link can see that photo.

IF SOMETHING GOES WRONG
  A pop-up shows the reason. The logs are in your home folder:
  FrameAtlas/launcher.log and FrameAtlas/frame-atlas.log. Older backups are in Library Data.

FIRST TIME ON THE PC
  1. Install Python 3.12 from python.org (tick "Add python.exe to PATH").
  2. Install Dropbox, sign in, and right-click the "Frame Atlas" folder >
     "Make available offline". Wait for it to finish.
  3. For Copy for Obsidian: install rclone (in Command Prompt:
     winget install Rclone.Rclone), then run "rclone config" and add a Dropbox
     remote named  dropbox
  4. Double-click the .bat. The first launch takes a few minutes to set itself up.
