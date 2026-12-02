# Ender3V3KE USB Camera Fix

A drop-in replacement for the Creality Helper Script's broken `S50usb_camera`
service, for rooted Ender3V3KE printers where the stock camera pipeline
doesn't work with a third-party USB camera.

## The problem this fixes

On this printer, the stock camera stack is a closed-source `cam_app` +
`mjpg_streamer` pipeline that's gated behind a Creality firmware-version
check and only works with Creality's own camera module. The Creality Helper
Script's fallback (`mjpg_streamer` + `input_uvc.so`) is ABI-broken on this
firmware build (`undefined symbol: parse_resolution_opt`) and never
produces a stream at all. Neither path has any recovery logic if the camera
re-enumerates to a new `/dev/videoN` node (e.g. after a USB glitch), which
on the stock setup meant **the camera only worked until the first USB
hiccup, and required a full reboot to recover.**

This fix replaces that service with:

1. **`ffmpeg`** capturing from the camera and continuously overwriting a
   single JPEG file at a fixed, low frame rate -- independent of whatever
   rate the camera's driver hands back.
2. **`mjpeg_server.py`**, a small multi-threaded Python HTTP server that
   serves that one file as a standard `multipart/x-mixed-replace` MJPEG
   stream to any number of simultaneous viewers (Mainsail/Fluidd widgets,
   browser tabs, etc. all work at once).
3. **A self-healing watchdog** (built into `S50usb_camera`) that:
   - re-scans for the camera's current `/dev/videoN` node and restarts
     capture automatically if the camera re-enumerates (no reboot needed),
   - actively detects a "frozen but still running" `ffmpeg` process (not
     just a crashed one) by watching the output frame file's timestamp,
     and force-restarts it if no new frame has appeared in 20 seconds,
   - gracefully terminates `ffmpeg` (SIGTERM, then SIGKILL only if needed)
     so the USB/V4L2 device is released cleanly between restarts,
   - detects a wedged **dwc2 USB host-controller channel** (a failure
     mode below ffmpeg entirely, where the device node still exists and
     opens fine but no video data can ever flow -- seen in `dmesg` as
     `dwc2_hc_halt() Channel can't be halted`) and automatically resets
     the controller itself via a sysfs unbind/bind cycle after 3
     consecutive capture attempts each produce zero frames, instead of
     looping forever on restarts that can never fix it. Can also be
     triggered by hand: `/etc/init.d/S50usb_camera reset-usb`.

## Requirements

- A rooted Ender3V3KE (or similar Creality printer) with the
  [Creality Helper Script](https://github.com/Guilouz/Creality-Helper-Script)
  installed.
- `ffmpeg` and `python3` available on the device. On this printer both come
  from Entware/opkg (`/opt/bin/ffmpeg`, `/opt/bin/python3`); if yours
  doesn't have them yet, install via `opkg install ffmpeg python3`.
- A USB camera that Linux's `uvcvideo` driver recognizes (check with
  `ls /sys/class/video4linux/` and `cat /sys/class/video4linux/videoX/name`
  after plugging it in).

## Installation

1. Copy both files to the printer:
   - `S50usb_camera` → `/etc/init.d/S50usb_camera`
   - `mjpeg_server.py` → `/usr/data/mjpeg_server.py`
2. Make the init script executable and strip any Windows line endings if
   you edited it on Windows:
   ```sh
   sed -i 's/\r$//' /etc/init.d/S50usb_camera
   chmod +x /etc/init.d/S50usb_camera
   ```
3. Edit `find_cam()` near the top of `S50usb_camera` if needed -- by
   default it matches a V4L2 device whose `name` contains `HD camera` and
   whose `index` is `0`. Check what your camera reports with:
   ```sh
   for d in /sys/class/video4linux/video*; do echo "$d: $(cat $d/name) (index $(cat $d/index))"; done
   ```
   and adjust the `grep` pattern in `find_cam()` to match your camera's
   reported name.
4. Start it:
   ```sh
   /etc/init.d/S50usb_camera start
   ```
5. Point your webcam viewer (Mainsail/Fluidd webcam settings, or just a
   browser) at:
   ```
   http://<printer-ip>:8080/
   ```
   using stream type "MJPEG-Streamer" (or equivalent "generic MJPEG
   stream" option).

## Usage

```sh
/etc/init.d/S50usb_camera start     # start the watchdog + capture + server
/etc/init.d/S50usb_camera stop      # stop everything, cleanly
/etc/init.d/S50usb_camera restart   # stop then start (use this after editing config)
/etc/init.d/S50usb_camera status    # check whether watchdog/ffmpeg/server are running
/etc/init.d/S50usb_camera reset-usb # manually force a dwc2 USB controller reset
                                     # (same recovery the watchdog applies automatically
                                     # after 3 consecutive zero-frame capture attempts --
                                     # useful if the feed is stuck and you don't want to
                                     # wait for the automatic threshold)
```

Since this is installed as an `S50*` init script, it also starts
automatically on every boot via BusyBox's `rcS`.

Logs (watchdog events, camera restarts, ffmpeg warnings) are written to
`/tmp/usb_camera_watchdog.log` (auto-rotated, capped at 200 lines).

## Changing resolution / frame rate / quality

All of the tunable settings are plain variables near the top of
`/etc/init.d/S50usb_camera`:

```sh
PORT=8080          # HTTP port the MJPEG stream is served on
RES=640x480        # capture resolution, must be one your camera supports
CAPTURE_FPS=5      # how many frames/sec ffmpeg pulls from the camera
SERVE_FPS=5        # how many frames/sec the HTTP server sends to each viewer
```

After changing any of these, apply the change with:

```sh
/etc/init.d/S50usb_camera restart
```

**This cannot be changed from Mainsail/Fluidd.** The webcam settings in
those UIs only control how the *browser* displays a stream URL (rotation,
aspect ratio, etc.) -- they have no knowledge of or control over this
custom ffmpeg/Python backend running on the printer's OS. The variables
above are the only place the actual capture rate is controlled.

### Important: check your camera's *actual* supported frame rates first

Don't just set `CAPTURE_FPS` to any number you want -- most UVC cameras
only support a handful of **discrete** capture intervals (e.g. only 30fps
*or* 5fps, nothing in between), not an arbitrary continuous range. Check
yours with:

```sh
v4l2-ctl -d /dev/videoX --list-formats-ext
```

(use whatever `/dev/videoX` your camera currently is -- see `find_cam()`
above, or `dmesg | tail` right after plugging it in)

This will list every supported resolution together with its supported
`Interval` (frame rate) options, e.g.:

```
[0]: 'YUYV' (YUYV 4:2:2)
    Size: Discrete 640x480
        Interval: Discrete 0.033s (30.000 fps)
        Interval: Discrete 0.200s (5.000 fps)
```

**Why this matters for CPU usage:** if you request a frame rate your
camera doesn't natively support (e.g. `CAPTURE_FPS=10` when only 30 and 5
are listed), the V4L2 driver typically can't honor it, and `ffmpeg` ends
up capturing at the *next available* native rate (usually the highest,
e.g. 30fps) and then discarding most of those frames in software via the
`-vf fps=N` filter to hit your requested output rate. Every one of those
discarded frames still costs full pixel-format-conversion CPU time before
being thrown away -- so an "unsupported" 10fps can end up costing *more*
CPU than a native 30fps capture would, and significantly more than
matching one of the camera's real native rates.

On the reference hardware this was built/tested on (a UVC camera with only
30/5fps discrete support, no onboard MJPEG encoding), the difference was
measured directly:

| Config | ffmpeg CPU (1 core) | Total system CPU |
|---|---|---|
| `CAPTURE_FPS=10` (not native -- falls back to 30fps capture + software drop) | ~68% | ~50-60% |
| `CAPTURE_FPS=5` (native) | ~34% | ~20-22% |

So: always pick a value from your own camera's `--list-formats-ext` output,
not an arbitrary "nice" number -- that's the difference between a cheap
and an expensive capture rate.

If your camera happens to support onboard/hardware MJPEG (check the
`--list-formats-ext` output for an `'MJPG'` entry, not just `'YUYV'`),
you can get much higher frame rates almost for free by switching the
`-input_format yuyv422` flag in the `ffmpeg` command (inside
`capture_loop()`) to `-input_format mjpeg` -- the camera does the JPEG
compression in hardware, so `ffmpeg` barely has to do any work regardless
of frame rate. This script defaults to `yuyv422` because the camera it was
built for only supports raw YUYV output.

## Files

- `S50usb_camera` -- the init.d service script (watchdog + ffmpeg capture
  loop + start/stop/status/restart handling)
- `mjpeg_server.py` -- the multi-client MJPEG HTTP server
