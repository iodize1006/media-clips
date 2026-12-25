# Tools

## On the server (in the image, run with `docker exec`)

| Tool | What it does |
|---|---|
| `library_sweep.py` | Exports sample clips across the library and checks each one (length, sound, subtitles, combing). |
| `sweep_explain.py` | Read-only facts behind each sweep failure. |
| `index_try.py` | Dry run of the dialogue index on a few files. |
| `index_missing.py` | Items the index hasn't read, from the media server's listings. |
| `index_compact_measure.py` | Measures the index compaction on a copy of the database. |
| `library_measure.py` | Search speed and index size numbers from the real library (read-only). |
| `match_report.py` | What Match subtitles to audio found. |
| `track_survey.py`, `subs_survey.py` | Subtitle tracks as the media server titles them. |
| `cut_gaps.py` | Shot-cut detection on one or more files. |
| `gif_caption_variants.py` | GIF caption test renders. |
| `ts_start_probe.py` | Checks exports from MPEG-TS sources start on the frame asked for. |
| `smaller_short_test.py` | Make smaller on short clips with this server's encoder(s): size against each limit. |
| `gif_vfr_probe.py` | GIFs from mixed-frame-rate files on this server's ffmpeg: even frames, none extra. |
| `go_public_check.py` | Security checklist before the app is reachable from the internet. |

`hwtest.py` (repo root) checks GPU decoding and encoding.

## On the server (from the checkout)

- `nas_test.sh`: the NAS-sized test: starts `nas_test.py` in a throwaway container with NAS limits beside the live app; `status`, `stop`, `report`.
- `mem_watch.sh`: logs the container's memory with what it's running, marking spikes, peaks and restarts.
- `licence_scan.sh`: lists the licences of what the built image ships, to check before publishing one.

## In the checkout (development)

- `run_tests.py`: the whole unit suite, naming every skip (`--strict` fails on any). Needs `pip install -r requirements-dev.txt`.
- `mock_server.py`: the real app against a fake media server and Tautulli, for the page checks below.
- Page checks (Playwright, against `python3 tools/mock_server.py --port <n>`): `overflow_check.py`, `fold_check.py`, `admin_page_check.py`, `refine_controls_check.py`, `cut_load_check.py`, `quick_one_tap_check.py`, `long_press_check.py`, `set_default_check.py`, `settings_layout_check.py`, `go_marker_check.py`, `snap_zones_check.py`, `signin_shell_check.py`, `keep_status_check.py`, `usage_label_check.py`, `clip_leak_check.py`, `done_screen_check.py`, `snap_bump_check.py`, and:
  - `admin_card_check.py`: `/admin`'s Reading subtitles card heads and Up next.
  - `admin_setup_check.py`: `/admin`'s Set up card and the task switches on the status card.
  - `burn_no_fit_check.py`: burn-in when no text is written for the voices heard.
  - `gif_caption_end_check.py`: a GIF caption reaching End is sent as reaching it exactly and stays on through the held last frame.
  - `gif_seam_cover_check.py`: a GIF preview's wrap from End back to Start.
  - `hdr_frames_check.py`: HDR titles' frames get Refine's lift in Find and Quick clip; SDR titles' don't.
  - `label_pick_check.py`: the ⓘ's Label track form keeps a value picked in its sheet.
  - `lit_cut_check.py`: a cut lights blue only while an edge is dragged onto it.
  - `room_note_check.py`: the temporary clip limit's line stays up while Export is greyed, previews included.
  - `line_ticks_check.py`: a tick under Refine's film for every line edge, however near a cut.
  - `preview_mend_check.py`: the preview plays again after the browser drops part of what the player holds.
  - `mode_switch_check.py`: Refine's grips, film and ticks hold still while the card fades out to Find.
  - `play_clip_check.py`: picking a clip in Find's full screen, Play clip, and Refine's arrow bar.
  - `preview_sound_check.py`: preview sound at End.
  - `quick_dialogue_status_check.py`: Quick clip's dialogue status, as Find's.
  - `quick_limit_check.py`: Quick clip holds the account's max clip length everywhere an edge moves.
  - `search_short_word_check.py`: search with a short last word still being typed.
  - `search_typing_check.py`: search while typing: overtaken searches are called off, the last one's results drawn.
  - `sheet_rows_check.py`: the title ⋯ sheet's rows.
  - `sidecar_read_check.py`: lines from a downloaded subtitle file while the file's own image track is read.
  - `split_warning_check.py`: the ⓘ's warning when burn-in and the dialogue lines are different scripts, or the same one out of sync.
  - `wide_desktop_check.py`: the wide layout with a mouse.
- `pgs_make.py`, `vobsub_make.py`: generate image-subtitle test files (used by the unit tests).
- `make_icons.py`: builds the app icons.
