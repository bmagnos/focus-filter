# Making a release

Installed copies look at the newest [release](https://github.com/bmagnos/focus-filter/releases),
not at the newest commit. A commit reaches nobody until it is part of a release.

1. Raise the number in `VERSION` (`1.2.3`: bigger change, new feature, fix) and commit it.
2. Run `powershell -ExecutionPolicy Bypass -File tools\release.ps1`. It checks that everything
   is committed, that the number is new and that no personal data goes out, builds
   `dist\FocusFilter-Setup.exe` and writes its checksum next to it. It publishes nothing.
3. Install that setup and try it on a stream.
4. Run the commands it printed. They upload a draft first, so nobody sees a release
   without its files. The last command makes it public.

A release needs the tag `vX.Y.Z` and exactly these two files. Without them it is ignored:

- `FocusFilter-Setup.exe`
- `FocusFilter-Setup.exe.sha256`, containing `<sha-256>  FocusFilter-Setup.exe`

Drafts and pre-releases are ignored too, so a pre-release is a way to share a test version.

**Something is wrong with a release:** delete it or mark it as a pre-release, and nobody else
gets it. Whoever has it already keeps it, because the app never goes back to a lower number:
fix it and release a higher one.

**The first release** also moves everyone who installed FocusFilter before there were
releases: at the next start `start.ps1` installs it, copies the corrections and paintings to
`%USERPROFILE%\.focusfilter\user`, and removes the old copy once the new one runs. If that
fails, the old one goes on working and tries again a day later, or with the next release.
