# Panasonic MDT Recovery

**English** · [Русский](README.ru.md)

Recover a Panasonic recording left as an `.MDT` file after power loss. This Python tool rebuilds the QuickTime index and writes a new `.MOV` alongside the source. It copies complete groups of video, audio and camera timecode without re-encoding. Processing stays on your computer.

> **Check the recording mode first.** This tool supports one Panasonic 1080p50 layout. The `.MDT` extension alone cannot identify it.

| Component | Supported layout |
| --- | --- |
| Video | H.264 High, 1920 × 1080, 50 progressive frames per second |
| Audio | Stereo PCM, 16-bit big-endian (`twos`), 48 kHz |
| Structure | Groups of 24 frames, paired timecodes and 23,040 stereo samples per group |
| Damage | Interrupted recording with an intact beginning and a missing MOV index |

4K, 25p, 60p, HEVC and other audio or frame layouts are outside this profile. A reference clip cannot add support for another mode.

## Quick start

1. **Copy the MDT from the card to a writable folder on your computer.** Keep the original. Allow slightly more free space than the size of the MDT.
2. Download and extract the project ZIP. Install [64-bit Python 3.9 or later](https://www.python.org/downloads/) if needed. No pip packages are required.
3. On Windows, double-click `Start_Windows.cmd`. On macOS or Linux, open a terminal in the extracted folder and run `python3 panasonic_mdt.py --lang en`.
4. Choose the interrupted MDT. Leave the MOV field blank to try the built-in profile. If you have an original, playable MOV from the same camera and recording mode, select it as the optional reference.
5. Click **Recover MOV**. Wait for the result, then import `clip_recovered.MOV` into an editor such as DaVinci Resolve. Check the beginning, middle and end for picture quality, colour and audio sync.

The input files are opened read-only. If the output name is taken, the tool uses `clip_recovered_2.MOV`, then `clip_recovered_3.MOV` and so on. The tool does not copy frames or audio from the reference.

## Command line

Run commands from the project directory. Replace the example paths with your own. The first example opens the window. The next two process a file immediately, with and without a reference.

### Windows 11 · PowerShell

```powershell
py -3 .\panasonic_mdt.py --lang en
py -3 .\panasonic_mdt.py --lang en "C:\Video\clip.MDT" "C:\Video\reference.MOV"
py -3 .\panasonic_mdt.py --lang en "C:\Video\clip.MDT"
```

If `py` is unavailable, try `python` in place of `py -3`.

### macOS and Linux · Terminal

```sh
python3 panasonic_mdt.py --lang en
python3 panasonic_mdt.py --lang en "$HOME/Downloads/clip.MDT" "$HOME/Downloads/reference.MOV"
python3 panasonic_mdt.py --lang en "$HOME/Downloads/clip.MDT"
```

| Option | Purpose |
| --- | --- |
| `--lang en` or `--lang ru` | Choose English or Russian. The default follows the Python locale, with English as the fallback. |
| `--help` | Show available arguments. |
| `--no-verify` | Skip the FFmpeg decode check. Use only if you plan to check the file yourself. |

The window uses Tkinter. If Tk or a graphical display is unavailable, enter the paths when prompted in a terminal. Press Enter to skip the reference. On Debian or Ubuntu, `sudo apt install python3 python3-tk ffmpeg` installs Python, window support and verification tools.

## Verification and limits

- **FFmpeg is optional and recommended.** If the [FFmpeg executable](https://ffmpeg.org/download.html) is available, the tool decodes all video and audio and checks the frame count before giving the file its final name. Run `ffmpeg -version` to check availability. On macOS with Homebrew, use `brew install ffmpeg`.
- **If verification fails**, the temporary output is discarded. Check the recording mode and try a matching, unedited camera MOV. When FFmpeg is unavailable, the tool saves the MOV with a warning. A successful decode alone cannot confirm correct colour or audio sync.
- **An incomplete final group is skipped.** Up to 0.48 seconds at the end may be omitted. At least one complete group is required. The tool cannot reconstruct missing bytes or repair corruption in the middle of a recording.
- **The MDT may lack codec settings.** The built-in profile contains only track and codec descriptions. A reference supplies its video sample description after layout checks. The tool cannot prove a perfect match. Camera-specific metadata such as lens settings and creation dates is omitted.
- **Test coverage.** A real 305.28-second recording with 15,264 frames passed full video and audio decoding on Windows. The macOS and Linux instructions have not been tested on those systems.

## Tests

From the repository root, run `python3 -m unittest discover -s tests -v` or `py -3 -m unittest discover -s tests -v` on Windows. The tests generate synthetic container data and cover indexing, truncation, reference validation, unique filenames, verification failure, large offsets and both languages. They do not require private recordings or FFmpeg and do not test real H.264 decoding.

If reporting a problem, include the camera model, recording mode, operating system, Python version and error text. Remove personal paths and avoid posting private footage.
