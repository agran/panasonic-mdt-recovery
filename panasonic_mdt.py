#!/usr/bin/env python3
"""Recover a Panasonic 1080p50 AVC/PCM MDT recording into a QuickTime MOV."""

import argparse
import base64
import locale
import mmap
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

# Minimal QuickTime track descriptions from a Panasonic 1080p50 recording.
# Contains no media, original timestamps, sample offsets or udta.
TEMPLATE = base64.b64decode(b"""
AAAAbG12aGQAAAAAAAAAAAAAAAAAAr8gAAAAAAABAAABAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAEA
AAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEAAACbnRyYWsAAABcdGtoZAAA
AA8AAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAA
AAAAAAAAAEAAAAAHgAAABDgAAAAAABR0cmVmAAAADHRtY2QAAAADAAAB9m1kaWEAAAAgbWRoZAAAAAAAAAAA
AAAAAAACvyAAAAAAVcQAAAAAACFoZGxyAAAAAG1obHJ2aWRlAAAAAAAAAAAAAAAAAAAAAa1taW5mAAAAFHZt
aGQAAAABAECAAIAAgAAAAAAhaGRscgAAAABkaGxyYWxpcwAAAAAAAAAAAAAAAAAAAAAkZGluZgAAABxkcmVm
AAAAAAAAAAEAAAAMYWxpcwAAAAEAAAFMc3RibAAAAURzdHNkAAAAAAAAAAEAAAE0YXZjMQAAAAAAAAABAAAA
AAAAAAAAAAAAAAAAAAeABDgASAAAAEgAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
ABj//wAAAMxhdmNDAWQAKv/hALVnZAAqrZRE1CG4ICEA8AxA3ShSHBowEnBhgbgH/KFIcGjAScGGBuAf9DIr
FcLYHiD6EAQQUDRgLOBqAf8IAggoGjAWcDUA/5SSZOqybciS5u22IIIERMIDBg0aNDALAIECCBAB8D8CCBAB
8A/6ESNE5PJVyVuSlbmiMTEAgBBBCCECABAwIIH4B/9gPAET8uAtwEBAUAAAPoAAGGoOjAAC7gAABUYCH/40
YAAXcAAAKjAQ//CgAQAEaO48sAAAABJjb2xybmNsYwABAAEAAQAAAVp0cmFrAAAAXHRraGQAAAAPAAAAAAAA
AAAAAAACAAAAAAAAAAAAAAAAAAAAAAAAAAABAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABA
AAAAAAAAAAAAAAAAAAAUdHJlZgAAAAx0bWNkAAAAAwAAAOJtZGlhAAAAIG1kaGQAAAAAAAAAAAAAAAAAALuA
AAAAAFXEAAAAAAAhaGRscgAAAABtaGxyc291bgAAAAAAAAAAAAAAAAAAAACZbWluZgAAABBzbWhkAAAAAAAA
AAAAAAAhaGRscgAAAABkaGxyYWxpcwAAAAAAAAAAAAAAAAAAAAAkZGluZgAAABxkcmVmAAAAAAAAAAEAAAAM
YWxpcwAAAAEAAAA8c3RibAAAADRzdHNkAAAAAAAAAAEAAAAkdHdvcwAAAAAAAAABAAAAAHBhbmEAAgAQAAAA
ALuAAAAAAAF9dHJhawAAAFx0a2hkAAAADwAAAAAAAAAAAAAAAwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB
AAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAABGW1kaWEAAAAgbWRoZAAAAAAA
AAAAAAAAAAACvyAAAAAAVcQAAAAAACFoZGxyAAAAAG1obHJ0bWNkAAAAAAAAAAAAAAAAAAAAANBtaW5mAAAA
SWdtaGQAAAAYZ21pbgAAAAAAQIAAgACAAAAAAAAAAAApdG1jZAAAACF0Y21pAAAAAAAAAAAADAAAAAAAAAAA
AAAAAAAAAAAAACFoZGxyAAAAAGRobHJhbGlzAAAAAAAAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAA
AQAAAAxhbGlzAAAAAQAAADpzdGJsAAAAMnN0c2QAAAAAAAAAAQAAACJ0bWNkAAAAAAAAAAEAAAAAAAAAAgAC
vyAAAA4QGQA=
""")
FTYP = bytes.fromhex("000000186674797071742020201107007174202070616e61")
GROUP = 24
TC_BYTES = GROUP * 4
AUDIO_SAMPLES = GROUP * 960
AUDIO_BYTES = AUDIO_SAMPLES * 4
MAX32 = 0xFFFFFFFF
BLOCK = 8 * 1024 * 1024
TICK = 3600  # 180000 Hz video timescale
KINDS = (b"vide", b"soun", b"tmcd")


LANG = "en"


def localized(en, ru):
    """Select a string using the language set on startup."""
    return ru if LANG == "ru" else en


def default_language():
    try:
        lang = locale.getlocale()[0] or ""
    except (ValueError, TypeError):
        lang = ""
    return "ru" if lang.lower().startswith("ru") else "en"


class RepairError(Exception):
    pass


def check(ok, message):
    if not ok:
        raise RepairError(message)


def pack(*values):
    return struct.pack(f">{len(values)}I", *values)


def num(data, off=0):
    return struct.unpack_from(">I", data, off)[0]


def box(tag, *parts):
    body = b"".join(parts)
    return pack(8 + len(body)) + tag + body


def items(data):
    pos = 0
    while pos < len(data):
        check(pos + 8 <= len(data), localized("Invalid MOV header.", "Повреждён заголовок MOV."))
        size = num(data, pos)
        check(
            8 <= size <= len(data) - pos,
            localized(
                "Invalid box structure in the reference MOV.", "Некорректная структура образца MOV."
            ),
        )
        yield data[pos + 4 : pos + 8], data[pos + 8 : pos + size]
        pos += size


def get(data, *tags):
    for tag in tags:
        data = next((b for t, b in items(data) if t == tag), None)
        check(
            data is not None,
            localized("Missing box in reference MOV — ", "В образце MOV нет блока ")
            + tag.decode("ascii"),
        )
    return data


def patch(data, offset, value):
    return data[:offset] + pack(value) + data[offset + 4 :]


def read_movie(path):
    with path.open("rb") as f:
        end = os.fstat(f.fileno()).st_size
        while f.tell() + 8 <= end:
            pos = f.tell()
            size, tag = struct.unpack(">I4s", f.read(8))
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
            if not size:
                size = end - pos
            check(
                f.tell() <= pos + size <= end,
                localized("Invalid MOV box size.", "Некорректный размер блока MOV."),
            )
            if tag == b"moov":
                check(
                    size <= 128 * 1024**2,
                    localized(
                        "The reference MOV header is too large.",
                        "Слишком большой заголовок образца MOV.",
                    ),
                )
                return f.read(pos + size - f.tell())
            f.seek(pos + size)
    raise RepairError(
        localized(
            "The reference has no moov box. Choose a playable MOV from your camera.",
            "В образце нет заголовка moov. Выберите исправный MOV с камеры.",
        )
    )


def tracks(movie):
    result = {}
    for tag, tr in items(movie):
        if tag == b"trak":
            kind = get(tr, b"mdia", b"hdlr")[8:12]
            check(
                kind not in result,
                localized(
                    "The MOV contains multiple tracks of the same type.",
                    "В MOV несколько дорожек одного типа.",
                ),
            )
            result[kind] = tr
    check(
        set(result) == set(KINDS),
        localized(
            "Choose a Panasonic MOV with video, stereo audio and timecode.",
            "Нужен MOV с видео, стереозвуком и таймкодом Panasonic.",
        ),
    )
    return [result[k] for k in KINDS]


def descriptions(ref):
    def stbl(t):
        return get(t, b"mdia", b"minf", b"stbl")

    defaults = [get(stbl(t), b"stsd") for t in tracks(TEMPLATE)]
    if not ref:
        return defaults
    movie = read_movie(ref)
    tr = tracks(movie)
    tables = [stbl(t) for t in tr]
    sd = [get(t, b"stsd") for t in tables]
    msg = localized(
        "Reference mismatch. Expected Panasonic 1920×1080 50p H.264, stereo 16-bit 48 kHz PCM and 24-frame groups.",
        "Образец не совпадает с поддерживаемым режимом Panasonic H.264 1920×1080 50p, стерео PCM 16 бит 48 кГц, группы по 24 кадра.",
    )
    check(num(get(movie, b"mvhd"), 12) == 180000, msg)
    for i, t in enumerate(tables):
        check(num(get(tr[i], b"mdia", b"mdhd"), 12) == (180000, 48000, 180000)[i], msg)
        check(num(get(t, b"stts"), 12) == (TICK, 1, TICK)[i], msg)
        check(num(get(t, b"stsc"), 12) == (GROUP, AUDIO_SAMPLES, GROUP)[i], msg)
        check(num(get(t, b"stsz"), 4) == (0, 4, 4)[i], msg)
    check(sd[1:] == defaults[1:] and sd[0][:8] == pack(0, 1), msg)
    check(sd[0][12:16] == b"avc1" and sd[0][40:44] == struct.pack(">HH", 1920, 1080), msg)
    check(get(tables[0], b"ctts")[8:24] == pack(1, 10800, 2, 0), msg)
    avcc = get(sd[0][94:], b"avcC")
    check(len(avcc) > 12 and avcc[:2] == b"\x01\x64" and avcc[4] & 3 == 3, msg)
    # Only the video description can differ from the built-in profile.
    return sd


def scan(m, notify):
    """Parse complete timecode, video and PCM groups from the mdat payload."""
    limit = len(m)
    check(
        m[:8] == pack(15) + b"free" and m[19:23] == b"mdat",
        localized(
            "Expected Panasonic MDT header missing. This format is unsupported.",
            "Не найден ожидаемый заголовок MDT Panasonic. Этот формат не поддерживается.",
        ),
    )
    start = 23
    pos = start
    offsets, sizes = [], []
    expected = None
    last_percent = 0
    while pos + TC_BYTES <= limit:
        base = pos
        codes = struct.unpack_from(">24I", m, pos)
        # At 50p each pair of frames shares a 25 Hz timecode.
        check(
            all(code == codes[0] + i // 2 for i, code in enumerate(codes))
            and (expected is None or codes[0] in (expected, expected % 2160000)),
            localized(
                f"Timecode mismatch in group {len(offsets) + 1}. Check the recording mode and file integrity.",
                f"Не совпадает таймкод группы {len(offsets) + 1}. Проверьте режим съёмки и целостность MDT.",
            ),
        )
        expected = codes[0] + GROUP // 2
        pos += TC_BYTES
        group_sizes = []
        for i in range(GROUP):
            frame = pos
            # Each AVC NAL starts with a 32-bit big-endian size.
            units = (9, 6, 6, 101) if i == 0 else (9, 6, 1 if i % 3 else 65)
            for unit in units:
                if limit - pos < 5:
                    break
                n = num(m, pos)
                check(
                    m[pos + 4] == unit and 0 < n <= 16 * 1024**2,
                    localized(
                        f"Unexpected layout at frame {len(sizes) + i + 1}. The mode may be unsupported or the recording damaged.",
                        f"Неизвестная структура видеокадра {len(sizes) + i + 1}. Этот режим не поддерживается или повреждена середина записи.",
                    ),
                )
                if pos + 4 + n > limit:
                    break
                if unit == 9:
                    check(
                        n == 2 and m[pos + 5] == (16 if not i else 80 if i % 3 else 48),
                        localized(
                            "Unexpected frame order for this recording mode.",
                            "Порядок кадров отличается от поддерживаемого режима.",
                        ),
                    )
                pos += 4 + n
            else:
                group_sizes.append(pos - frame)
                continue
            break
        if len(group_sizes) != GROUP or pos + AUDIO_BYTES > limit:
            break
        offsets.append((base + TC_BYTES, pos, base))
        sizes.extend(group_sizes)
        pos += AUDIO_BYTES
        pct = pos * 100 // limit
        if pct >= last_percent + 10:
            notify(localized(f"Scanning MDT — {pct}%", f"Разбор MDT — {pct}%"))
            last_percent = pct
    check(
        offsets,
        localized(
            "No complete group of 24 frames with audio was found.",
            "Не нашлось ни одной полной группы из 24 кадров со звуком.",
        ),
    )
    check(
        len(sizes) * TICK <= MAX32,
        localized(
            "Recording exceeds the duration limit of this MOV format.",
            "Запись длиннее допустимого для этой версии MOV.",
        ),
    )
    end = offsets[-1][1] + AUDIO_BYTES
    return start, end, offsets, sizes


def sample_table(desc, offs, count, size, tick, frames, wide):
    parts = [box(b"stsd", desc), box(b"stts", pack(0, 1, len(offs) * count, tick))]
    if frames is not None:
        n = len(frames)
        parts.append(box(b"stss", pack(0, len(offs), *range(1, n + 1, GROUP))))
        parts.append(box(b"ctts", pack(0, 2 * n // 3), pack(1, 10800, 2, 0) * (n // 3)))
        parts.append(box(b"sdtp", pack(0), bytes([64, 8, 8]) * (n // 3)))
        stsz = box(b"stsz", pack(0, 0, n), pack(*frames))
    else:
        stsz = box(b"stsz", pack(0, size, len(offs) * count))
    parts.append(box(b"stsc", pack(0, 1, 1, count, 1)))
    parts.append(stsz)
    if wide:
        parts.append(box(b"co64", pack(0, len(offs)), struct.pack(f">{len(offs)}Q", *offs)))
    else:
        parts.append(box(b"stco", pack(0, len(offs), *offs)))
    return box(b"stbl", *parts)


def rebuild_track(tr, stbl, duration, media_duration, edit):
    parts = [box(b"tkhd", patch(get(tr, b"tkhd"), 20, duration))]
    if edit is not None:
        parts.append(box(b"edts", box(b"elst", pack(0, 1, duration, edit, 65536))))
    for tag, body in items(tr):
        if tag == b"tref":
            parts.append(box(tag, body))
    md = get(tr, b"mdia")
    mdh = patch(get(md, b"mdhd"), 16, media_duration)
    mi = box(b"minf", *(box(a, b) if a != b"stbl" else stbl for a, b in items(get(md, b"minf"))))
    parts.append(box(b"mdia", box(b"mdhd", mdh), box(b"hdlr", get(md, b"hdlr")), mi))
    return box(b"trak", *parts)


def header(sd, start, end, offsets, sizes):
    payload = end - start
    n = len(sizes)
    duration = n * TICK
    mdat = (
        pack(payload + 8) + b"mdat"
        if payload + 8 <= MAX32
        else pack(1) + b"mdat" + struct.pack(">Q", payload + 16)
    )
    # Grow the header area as needed and switch to 64-bit offsets for large files.
    reserved = 524288
    while True:
        delta = reserved + len(mdat) - start
        wide = end + delta > MAX32
        vo, ao, to = [[o[i] + delta for o in offsets] for i in range(3)]
        vt, at, tt = tracks(TEMPLATE)
        v = sample_table(sd[0], vo, GROUP, 0, TICK, sizes, wide)
        a = sample_table(sd[1], ao, AUDIO_SAMPLES, 4, 1, None, wide)
        t = sample_table(sd[2], to, GROUP, 4, TICK, None, wide)
        mv = box(
            b"moov",
            box(b"mvhd", patch(get(TEMPLATE, b"mvhd"), 16, duration)),
            rebuild_track(vt, v, duration, duration, TICK),
            rebuild_track(at, a, duration, n * 960, 0),
            rebuild_track(tt, t, duration, duration, None),
        )
        gap = reserved - len(FTYP) - len(mv)
        if gap >= 8:
            return FTYP + mv + box(b"free", bytes(gap - 8)) + mdat
        reserved = ((len(FTYP) + len(mv) + 8 + 65535) // 65536) * 65536


def verify(path, n, ffmpeg, notify):
    notify(
        localized(
            "FFmpeg is decoding all video and audio…",
            "Проверка FFmpeg — декодирую видео и звук целиком…",
        )
    )
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-err_detect",
        "explode",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-fps_mode",
        "passthrough",
        "-progress",
        "pipe:1",
        "-nostats",
        "-f",
        "null",
        "-",
    ]

    def run(cmd):
        return subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    proc = run(command)
    if proc.returncode and "Unrecognized option 'fps_mode'" in proc.stderr:
        i = command.index("-fps_mode")
        command[i : i + 2] = ["-vsync", "0"]
        proc = run(command)
    stats = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    check(
        proc.returncode == 0
        and stats.get("progress") == "end"
        and stats.get("frame", "").strip() == str(n),
        localized(
            "FFmpeg could not verify all frames. Check the recording mode and reference. ",
            "FFmpeg не смог подтвердить все кадры. Проверьте режим съёмки и образец. ",
        )
        + proc.stderr[-500:].strip(),
    )


def publish(tmp, src):
    # Reserve a unique name even when two instances run at once.
    for i in range(1, 10001):
        suffix = "_recovered" + ("" if i == 1 else "_" + str(i)) + ".MOV"
        out = src.with_name(src.stem + suffix)
        try:
            if os.name == "nt":
                os.rename(tmp, out)  # Windows rejects existing targets.
            else:
                try:
                    os.link(tmp, out)
                except FileExistsError:
                    raise
                except OSError:
                    # exFAT and some network drives lack hard links.
                    with out.open("xb"):
                        pass
                    try:
                        os.replace(tmp, out)
                    except OSError:
                        if out.stat().st_size == 0:
                            out.unlink()
                        raise
            return out
        except FileExistsError:
            continue
    raise RepairError(
        localized(
            "Could not find an available output name.",
            "Не удалось подобрать свободное имя результата.",
        )
    )


def recover(src, ref=None, no_verify=False, notify=print):
    src = Path(src).expanduser().absolute()
    check(
        src.is_file() and src.suffix.lower() == ".mdt",
        localized("Select an existing .MDT file.", "Укажите существующий файл .MDT."),
    )
    check(
        src.stat().st_size > 23,
        localized("MDT is empty or too short.", "MDT пустой или слишком короткий."),
    )
    if ref:
        ref = Path(ref).expanduser().absolute()
        check(
            ref.is_file() and ref.suffix.lower() == ".mov",
            localized("Select a valid .MOV reference.", "Укажите исправный файл .MOV."),
        )
    sd = descriptions(ref)
    notify(
        localized("Using settings from the reference MOV.", "Использую настройки из MOV.")
        if ref
        else localized(
            "Using the built-in Panasonic 1080p50 profile.",
            "Использую встроенные настройки Panasonic 1080p50.",
        )
    )
    ffmpeg = None if no_verify else shutil.which("ffmpeg")
    if not no_verify and not ffmpeg and sys.platform == "darwin":
        for name in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if os.path.isfile(name) and os.access(name, os.X_OK):
                ffmpeg = name
                break
    tmp = None
    try:
        with src.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            start, end, offsets, sizes = scan(m, notify)
            n = len(sizes)
            head = header(sd, start, end, offsets, sizes)
            total = len(head) + end - start
            tail = len(m) - end
            check(
                shutil.disk_usage(src.parent).free >= total,
                localized(
                    f"The output requires {total / 1e9:.2f} GB of free space.",
                    f"Нужно освободить место для файла размером {total / 1e9:.2f} ГБ.",
                ),
            )
            notify(
                localized(
                    f"Found {n} frames. Writing MOV…", f"Найдено {n} кадров. Записываю новый MOV…"
                )
            )
            with tempfile.NamedTemporaryFile(
                dir=src.parent, prefix=".mdt-", suffix=".part", delete=False
            ) as w:
                tmp = Path(w.name)
                w.write(head)
                percent = 0
                for pos in range(start, end, BLOCK):
                    stop = min(end, pos + BLOCK)
                    w.write(m[pos:stop])
                    pct = (stop - start) * 100 // (end - start)
                    if pct >= percent + 10:
                        notify(localized(f"Writing MOV — {pct}%", f"Запись MOV — {pct}%"))
                        percent = pct
            check(
                tmp.stat().st_size == total,
                localized("The output file is incomplete.", "Файл записался не полностью."),
            )
            with tmp.open("rb") as r:
                check(
                    r.read(len(head)) == head,
                    localized("MOV header verification failed.", "Ошибка проверки заголовка MOV."),
                )
        if ffmpeg:
            verify(tmp, n, ffmpeg, notify)
            status = localized(
                "FFmpeg verified the frame count and decoded all audio and video.",
                "FFmpeg проверил все кадры и звук.",
            )
        else:
            status = (
                localized("Decode verification disabled.", "Проверка декодирования отключена.")
                if no_verify
                else localized(
                    "FFmpeg was not found. Decoding was not verified. Check the clip in your editor.",
                    "FFmpeg не найден. Декодирование не проверено. Проверьте клип в редакторе.",
                )
            )
        out = publish(tmp, src)
        seconds = n / 50
        return localized(
            f"Saved\n{out}\n\n1920×1080, 50p, 48 kHz stereo\n{n} frames, {seconds:.2f} s\nSkipped {tail} trailing MDT bytes.\n{status}",
            f"Сохранено\n{out}\n\n1920×1080, 50p, стерео 48 кГц\n{n} кадров, {seconds:.2f} с.\nПропущено в конце MDT — {tail} байт.\n{status}",
        )
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def window(tk, root, no_verify):
    from tkinter import filedialog, messagebox, ttk

    root.title("Panasonic MDT → MOV")
    root.resizable(True, False)
    body = ttk.Frame(root, padding=18)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    ttk.Label(
        body,
        text=localized("Panasonic MDT recovery", "Восстановление Panasonic MDT"),
        font=("TkDefaultFont", 15, "bold"),
    ).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(
        body,
        text=localized(
            "H.264 1920×1080 50p only  •  16-bit 48 kHz stereo PCM",
            "Только H.264 1920×1080 50p  •  PCM 16 бит, 48 кГц, стерео",
        ),
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 14))
    src, ref, status = (
        tk.StringVar(),
        tk.StringVar(),
        tk.StringVar(
            value=localized(
                "The new MOV will appear next to the MDT.", "Новый MOV появится рядом с MDT."
            )
        ),
    )
    events = queue.Queue()
    widgets = []

    def choose(var, ext):
        p = filedialog.askopenfilename(
            parent=root,
            title=localized("Select ", "Выберите ") + ext,
            filetypes=[
                (ext, ("*." + ext, "*." + ext.lower())),
                (localized("All files", "Все файлы"), "*"),
            ],
        )
        if p:
            var.set(p)

    for row, var, ext, label in [
        (2, src, "MDT", localized("Interrupted MDT recording", "Повреждённая запись MDT")),
        (
            4,
            ref,
            "MOV",
            localized(
                "Matching MOV from the same camera (optional)",
                "Исправный MOV с той же камеры (необязательно)",
            ),
        ),
    ]:
        ttk.Label(body, text=label).grid(row=row, column=0, columnspan=2, sticky="w")
        ent = ttk.Entry(body, textvariable=var, width=57)
        ent.grid(row=row + 1, column=0, sticky="ew", pady=(3, 12))
        btn = ttk.Button(
            body, text=localized("Browse…", "Выбрать…"), command=lambda v=var, e=ext: choose(v, e)
        )
        btn.grid(row=row + 1, column=1, padx=(8, 0), pady=(3, 12))
        widgets.extend([ent, btn])
    ttk.Label(
        body,
        text=localized(
            "Leave the MOV field blank to use the built-in camera profile.",
            "Если поле MOV пустое, используются встроенные параметры камеры.",
        ),
    ).grid(row=6, column=0, columnspan=2, sticky="w")
    bar = ttk.Progressbar(body, mode="indeterminate")
    bar.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(16, 8))
    ttk.Label(body, textvariable=status, wraplength=450).grid(
        row=8, column=0, columnspan=2, sticky="w"
    )

    def worker(a, b):
        try:
            msg = recover(a, b, no_verify, lambda text: events.put(("info", text)))
            events.put(("ok", msg))
        except Exception as exc:  # noqa: BLE001 - return worker errors to the GUI
            events.put(("error", str(exc)))

    def poll():
        while not events.empty():
            kind, text = events.get()
            if kind == "info":
                status.set(text)
                continue
            bar.stop()
            for w in widgets:
                w.configure(state="normal")
            root.protocol("WM_DELETE_WINDOW", root.destroy)
            if kind == "ok":
                status.set(
                    localized(
                        "Done. The source files are unchanged.", "Готово. Исходные файлы сохранены."
                    )
                )
                messagebox.showinfo(localized("MOV saved", "MOV сохранён"), text, parent=root)
            else:
                status.set(localized("Recovery failed.", "Восстановление не выполнено."))
                messagebox.showerror(localized("Error", "Ошибка"), text, parent=root)
            return
        root.after(100, poll)

    def start():
        if not src.get().strip():
            choose(src, "MDT")
        if not src.get().strip():
            return
        for w in widgets:
            w.configure(state="disabled")
        root.protocol(
            "WM_DELETE_WINDOW",
            lambda: messagebox.showinfo(
                localized("Working", "Идёт обработка"),
                localized(
                    "Please wait for processing to finish.", "Дождитесь окончания обработки."
                ),
                parent=root,
            ),
        )
        bar.start()
        threading.Thread(target=worker, args=(src.get().strip(), ref.get().strip())).start()
        root.after(100, poll)

    go = ttk.Button(body, text=localized("Recover MOV", "Восстановить MOV"), command=start)
    go.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(14, 0))
    widgets.append(go)
    root.mainloop()


def main():
    global LANG
    # Resolve language before building help, including when --help is first.
    early = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    early.add_argument("--lang", choices=["en", "ru"], default=default_language())
    LANG = early.parse_known_args()[0].lang
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description=localized(
            "Recover a Panasonic 1080p50 MDT recording into a MOV.",
            "Восстановление Panasonic MDT 1080p50 в MOV.",
        ),
    )
    parser.add_argument(
        "--lang",
        choices=["en", "ru"],
        default=LANG,
        help=localized("interface language", "язык интерфейса"),
    )
    parser.add_argument(
        "mdt", nargs="?", help=localized("interrupted MDT recording", "повреждённый MDT")
    )
    parser.add_argument(
        "mov",
        nargs="?",
        help=localized(
            "matching original MOV from the same camera (optional)",
            "исправный MOV с теми же настройками (необязательно)",
        ),
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help=localized("skip FFmpeg decoding", "пропустить декодирование FFmpeg"),
    )
    args = parser.parse_args()
    if not args.mdt:
        try:
            import tkinter as tk

            root = tk.Tk()
        except (ImportError, RuntimeError):
            root = None
        except tk.TclError:
            root = None
        if root is not None:
            window(tk, root, args.no_verify)
            return
        print(
            localized(
                "Window unavailable. Enter the file paths in this terminal.",
                "Окно недоступно. Вставьте пути к файлам в терминал.",
            )
        )
        args.mdt = input(localized("MDT file > ", "Файл MDT > ")).strip().strip('"').strip("'")
        args.mov = (
            input(localized("Reference MOV or Enter > ", "Исправный MOV или Enter > "))
            .strip()
            .strip('"')
            .strip("'")
        )
    print(recover(args.mdt, args.mov, args.no_verify))


if __name__ == "__main__":
    try:
        main()
    except (RepairError, OSError, ValueError, struct.error, OverflowError, EOFError) as exc:
        sys.exit(localized("Recovery failed. ", "Ошибка восстановления. ") + str(exc))
    except KeyboardInterrupt:
        sys.exit(localized("Stopped by user.", "Остановлено пользователем."))
