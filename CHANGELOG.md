# Changelog

What changed in each release, for people running Media Clips.

## Unreleased

- **Tautulli is optional.** Leave out `TAUTULLI_URL` and `TAUTULLI_API_KEY` and History comes from Plex: one row per title at its latest viewing. Titles stopped within the first ten minutes or so can be missing there. With Tautulli set up nothing needs changing.
- History: a play whose file was since replaced or upgraded shows and opens the copy in the library now, instead of "file removed".
- History: plays of the same title within two weeks are one row. A later rewatch keeps its own.
- Seen marks and open reports stay with a title when its file is replaced. A report then says the file was replaced since.
- Frames view: a switch at the top for how close together the frames are, 10 s, 5 s or as close as the media server's thumbnails go (usually 2 s). It opens at 10 s, where it was always 5 s.
- Done screen: the text to copy has the clip's start and end, not only its start.
- Posters, Now playing and title details come straight from Plex, so they keep working while Tautulli is down.
- Users other than the server owner get their own stop point and their own chosen tracks when opening a title from the library.
- With `OWNER_PLEX_ID` missing, the container's log names the number to use.
- Play clip stays on screen in full screen while a search is on, just under the search field.
- Chinese, Japanese, Korean and Thai text no longer draws as boxes in burned-in subtitles, GIF captions and attribution. The image is about 40 MB larger for the fonts.
- GIF preview: the loop could show a moment of the next shot when the browser was slow to report frames, or flash the last frame again after jumping back to the start.
- GIF preview: a caption reaching the end could blink off at each loop. The exported GIF had it throughout.
- `APP_VARIANT` (`dev` or `demo`) gives a second copy of the app its own name and home screen icon.

## 1.0.0

First public release.
