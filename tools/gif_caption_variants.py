"""tools/gif_caption_variants.py - the same captioned GIF rendered a few ways.

A dithered GIF caption has rough edges while the picture looks fine: the
caption is drawn sharp, then the 128-colour Bayer dither speckles its
anti-aliased edges. This renders one clip four ways, to compare by eye and
by size:

  a-plain-360    360 px, ~12 fps, 128 colours, Bayer dither on everything
  b-crisp-360    same, but the caption's pixels are not dithered
  c-480          480 px at ~10 fps, otherwise as a
  d-crisp-480    480 px at ~10 fps, caption not dithered

"Not dithered": the caption is mapped straight to the nearest palette
colour while the picture keeps its dither, so the text edges stay clean.
The app's exports do this (gif.py, crisp_graph).

    docker exec -it media-clips python3 /app/tools/gif_caption_variants.py \\
        "/path/to/media/Show/Season 01/S01E01.mkv" 754.2 758.9 "The caption text" --out /config/gif-test

    --caption2 "..."   a second line half way through (to see two captions)
    --only b,d         render only some variants

Writes <out>/<variant>.gif and prints each one's size. Read-only towards the
library and the app's database. HDR sources aren't tone-mapped here: use an
SDR file. Nothing in the app changes.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gif as G  # noqa: E402

VARIANTS = {
    "a-plain-360": dict(width=360, fps=12.5, crisp=False),
    "b-crisp-360": dict(width=360, fps=12.5, crisp=True),
    "c-480":       dict(width=480, fps=10.0, crisp=False),
    "d-crisp-480": dict(width=480, fps=10.0, crisp=True),
}


def probe(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
                        "stream=width,height,avg_frame_rate,r_frame_rate", "-of", "json", src],
                       capture_output=True, text=True, timeout=60, check=True)
    s = json.loads(r.stdout)["streams"][0]
    fps = s.get("avg_frame_rate") or s.get("r_frame_rate")
    if not fps or fps.startswith("0/"):
        fps = s.get("r_frame_rate")
    return (int(s["width"]), int(s["height"])), fps


def build(src, start, end, caption, size, fps, v, work, out_path):
    G.GIF_WIDTH, G.GIF_FPS = v["width"], v["fps"]     # read by out_size / frame_step / final_delay
    w, h = G.out_size(size, G.probe_sar(src))
    t0 = max(0.0, start - G.READ_PAD)
    chain = G.grid_chain(src, t0, fps, keep=(start, end)) + [f"scale={w}:{h}:flags=lanczos", "setsar=1"]
    ass = os.path.join(work, "caption.ass")
    with open(ass, "w", encoding="utf-8") as f:
        f.write(G.caption_ass(caption, w, h))
    sub = f"subtitles=filename={ass}:fontsdir={G.FONT_DIR}"
    pal = f"palettegen=max_colors={G.MAX_COLORS}:stats_mode=full"
    dith = "paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle"
    if not v["crisp"]:
        graph = (f"[0:V:0]{','.join(chain)},{sub},split[a][b];"
                 f"[a]{pal}[pal];[b][pal]{dith}[out]")
    else:
        # The caption's pixels: where the captioned frame differs from the
        # plain one (grown 1 px to take the outline's soft fringe). There the
        # undithered mapping is used, everywhere else the dithered one; the
        # merge is all palette colours, so the last mapping changes nothing.
        graph = (f"[0:V:0]{','.join(chain)},split[n0][n1];"
                 f"[n0]{sub},split=4[cp][cd][cf][cm];"
                 f"[cp]{pal},split=3[p1][p2][p3];"
                 f"[cd][p1]{dith},format=gbrp[d];"
                 f"[cf][p2]paletteuse=dither=none,format=gbrp[f];"
                 f"[cm]format=gbrp[cm2];[n1]format=gbrp[n2];"
                 f"[cm2][n2]blend=all_mode=difference,format=gray,"
                 f"lut=c0='if(gt(val,6),255,0)',dilation,format=gbrp[m];"
                 f"[d][f][m]maskedmerge,format=rgb24[mm];"
                 f"[mm][p3]paletteuse=dither=none[out]")
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{t0:.3f}", "-t", f"{end + G.READ_PAD - t0:.3f}", "-i", src,
            "-filter_complex", graph, "-map", "[out]", "-an", "-sn", "-map_metadata", "-1",
            "-loop", "0", *G.final_delay(fps), "-f", "gif", out_path]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("start", type=float, help="seconds into the file")
    ap.add_argument("end", type=float, help="seconds into the file (at most 10 s after start)")
    ap.add_argument("caption")
    ap.add_argument("--caption2", default="")
    ap.add_argument("--out", default="/config/gif-test")
    ap.add_argument("--only", default="", help="comma-separated variant letters or names")
    a = ap.parse_args()
    err = G.check_length(a.end - a.start)
    if err or a.end <= a.start:
        sys.exit(err or "end must be after start")
    mid = a.start + (a.end - a.start) / 2 if a.caption2 else a.end
    lines = [(a.start, mid, a.caption)] + ([(mid, a.end, a.caption2)] if a.caption2 else [])
    caption = G.clean_caption(lines, a.start, a.end)
    size, fps = probe(a.src)
    os.makedirs(a.out, exist_ok=True)
    want = [x.strip() for x in a.only.split(",") if x.strip()]
    for name, v in VARIANTS.items():
        if want and not any(name == x or name.startswith(x + "-") for x in want):
            continue
        out = os.path.join(a.out, f"{name}.gif")
        with tempfile.TemporaryDirectory() as work:
            r = subprocess.run(build(a.src, a.start, a.end, caption, size, fps, v, work, out),
                               capture_output=True, text=True)
        if r.returncode:
            print(f"{name:12}  failed: {r.stderr.strip()[-400:]}")
            continue
        print(f"{name:12}  {os.path.getsize(out) / 1e6:5.2f} MB  {out}")


if __name__ == "__main__":
    main()
