# GREYWARD Office updates

Public distribution component for GREYWARD Writer, Sheets, PDF and Slides.
These customized applications are based on the work of the ArtCraft team:
[WordCraft](https://github.com/storytold/wordcraft), [GridCraft](https://github.com/storytold/gridcraft), [PdfCraft](https://github.com/storytold/pdfcraft), [DeckCraft](https://github.com/storytold/deckcraft).

GREYWARD branding does not make these official ArtCraft builds. Original
licenses, attribution and corresponding sources accompany each generation.

## Installing updates

Open **Security Center → Updates** in GREYWARD and check for updates. The
[signed channel](channel/f44-x86_64/mirrorlist.txt) supplies the four RPMs.
The [release archive](https://github.com/MANTIS-devlab/GREYWARD-office-updates/releases)
also contains the corresponding sources and build records.

## Desktop integration

The Linux desktop draws the window frame for all four apps. Each document
window shows its application name in the task switcher. The row below the
frame holds the app's shortcuts, tabs or document commands.

The [Office palette](packaging/greyward-office/graphite.json) pairs graphite
and silver surfaces with the colours of the four application icons. Writer
uses blue, Sheets green, Slides copper and PDF rose. A fresh profile
defaults to dark graphite. In System mode, Writer and PDF follow the
desktop's colour preference when it supplies one. Existing profiles keep
their saved appearance. Changing the interface leaves document colours,
print settings and presentation themes alone.

## How a generation is published

The hourly workflow checks whether the six-day cycle is due. Failed attempts
retry after 24 hours. A repaired source lock or build recipe can retry a
failed cycle once on the next run. Discovery checks up to 20 releases in
small pages and verifies the official latest stable release when nightlies
fill the listing.

Each RPM build checks the embedded light and dark palettes. Native tests
cover Writer's window titles and theme settings, Sheets' formula contrast,
Slides' controls and PDF's pinned tools. A missing required test fails the build.

Each packaged application starts on a private X11 display with networking
disabled. The release checks verify its desktop ID, request for native
window controls, rendered Office colours and absence of new network
listeners. The transfer and signing jobs both require those results.
These checks complement manual review on the GREYWARD Wayland desktop.

Manual pilots build and test only. The signed channel remains on the last
generation that passed native DNF verification.

The repository retains the current and two preceding complete four-app
generations. An obsolete
fourth generation can remain for 48 hours during safe expiry. The next check
can clear a private draft once GitHub confirms its owning run failed.
Other interrupted drafts retain the existing 48-hour expiry.

Updated applications build first so a new compatibility issue surfaces
before the unchanged siblings are rebuilt. Each generation still requires
all four applications. License checks accept new OR combinations of
previously reviewed alternatives. A license with an exception must be
approved as a pair. Unknown terms still stop the entire release.

Builds have no signing or publication credentials. A separate transfer job
moves one application at a time into a private draft and removes the Actions
artifact. Each transfer has a 450 MiB limit within the 500 MiB free storage
allowance. Signing is a different job. Native DNF verification and a pinned
public key gate the channel. Failed compatibility checks keep the prior version.

The same adaptation code checks candidates and builds RPMs. Desktop identity,
update routing and packaging inputs have required checks. A marked presentation
edit that no longer matches is recorded and leaves the upstream text or styling
in place. GREYWARD icons and marks are installed from the packaging assets.
License checks accept a moved notice when its bytes and asset references still
match, and retain notices for approved third-party terms.

When Cargo locks two dependencies with the same crate name and version to
different sources, the RPM uses an isolated offline Cargo cache. The build
keeps the pinned commits and records their checksums in its provenance.
Shallow Cargo Git caches keep source RPMs within the build budget.

This repository is a reviewed component export of [GREYWARD](https://github.com/MANTIS-devlab/GREYWARD), not a development-machine image.
