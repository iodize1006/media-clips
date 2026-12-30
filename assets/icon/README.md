# App icon

**The design:** a film strip with two sprocket holes of grey film each side and four of orange in the middle (the clip). A Start and an End stick mark the cut points, reaching 24 px past the film at top and bottom on the 512 px canvas.

Everything here comes from `tools/make_icons.py`. Change the design there and run it again, rather than editing files by hand: it writes the SVGs here, the PNGs in `png/`, and the icons the app serves in `static/`.

## What the app uses today (dark)

| File in `static/` | Used by |
|---|---|
| `icon-192.png`, `icon-512.png` | Browser tab, manifest (`any`), the sign-in page |
| `icon-maskable-512.png` | Android's home screen (manifest `maskable`): full bleed, the art shrunk into the 80 % safe circle |
| `apple-touch-icon.png` (180) | iPhone and iPad home screen: a square tile, iOS rounds the corners itself |
| `icon-mono-512.png` | Manifest `monochrome`: Android's themed icons, if Chrome ever uses it for installed web apps (it doesn't yet, Nov 2026) |

## A second copy's icons

A development or demo copy (`APP_VARIANT`, `docs/environment.md`) has its own, in `static/variants/dev/` and `static/variants/demo/` under the same file names, with the SVGs here (`icon-dev-*`, `icon-demo-*`):

- **dev:** the film strip as a chalk sketch on dark graph paper, the sticks white.
- **demo:** the normal icon with DEMO across the clip. The letters are drawn, not a font, so they come out the same on any machine.

## Kept for later

Home-screen web apps can't switch icons with light and dark mode (Nov 2026: no support in iOS or Chrome; the manifest spec is still discussing it). So the dark icon ships, and the rest waits here:

- **Light set** (`icon-light-*`): a light tile (the app's light page colour), mid-grey film, darker orange sticks so they show on the pale tile. For when web apps can offer a light and a dark icon, or for a native app's light appearance.
- **One colour** (`icon-mono.svg`, `png/icon-mono-*`): a white silhouette on transparent, the grey film at 45 % so the clip still stands out. For Android themed icons and iOS's tinted appearance in a native app.
- **Full-bleed tiles** (`icon-*-full`, up to 1024 px): square, no rounded corners, as app stores and Xcode / Android Studio want them.

Kinds: `any` = rounded tile; `full` = square tile; `maskable` = square tile with the art inside Android's safe circle. Sizes: 180, 192, 512, 1024.

## Jellyfin

With Jellyfin (likely 2.0), the icon takes the server's colour along with the accent (README → Roadmap). It's set at first install, when the server is connected, so nobody's installed icon has to change later. Swap the `clip` and `stick` colours in `THEMES` for a Jellyfin variant.
