#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MediaForge: photo and video tools for editing, conversion, and metadata."""
# Copyright © 2026 Rickard Längkvist
import os
import re
import shutil
import subprocess
import sys
import time
import platform
import tempfile
import csv
import json
import hashlib
import io
import stat
import zipfile
import urllib.request
from urllib.parse import quote
from fractions import Fraction
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

import logging
from logging.handlers import TimedRotatingFileHandler

APP_DIR = Path(__file__).resolve().parent
APP_DATA_DIR = APP_DIR / 'MediaForge_Data'
OUTPUT_DIR = APP_DATA_DIR / 'Output'
SETTINGS_DIR = APP_DATA_DIR / 'Settings'
LOG_DIR = APP_DIR / 'Logs'
LEGACY_LOG_DIR = APP_DATA_DIR / 'Logs'
LOG_ARCHIVE_DIR = LOG_DIR / 'Archive'
LOG_FILE = LOG_DIR / 'mediaforge.log'
ERROR_LOG_FILE = LOG_DIR / 'errors.log'
SETTINGS_FILE = SETTINGS_DIR / 'preferences.ini'
APP_VERSION = '0.0.2'
APP_COPYRIGHT = 'Copyright © 2026 Rickard Längkvist'
UPDATE_REMOTE_URL = 'https://github.com/Tokke2/MediaConverterPro.git'
UPDATE_RELEASE_API = 'https://api.github.com/repos/Tokke2/MediaConverterPro/releases/latest'
SWISH_NUMBER = '0721817177'  # Fixed maintainer-configured Swish number; never user-editable and never shown in plain text.
KOFI_URL = 'https://ko-fi.com/tokke2'  # Fixed maintainer-configured destination; never user-editable.
PAYPAL_URL = 'https://paypal.me/Rickard3dPrint'  # Fixed maintainer-configured destination; never user-editable.
LICENSE_FILE = APP_DIR / 'LICENSE'
UPDATEABLE_RELEASE_FILES = {
    '.gitignore', 'AGENTS.md', 'LICENSE', 'README.md', 'README_fotoverktyg.md', 'SUPPORT.md',
    'Starta_Fotoverktyg.ps1', 'Starta_Fotoverktyg.vbs', 'Uppdatera_Release.ps1',
    'Uppdatera_MediaForge.ps1', 'Uppdatera_MediaForge.vbs',
    'fotoverktyg.pyw', 'fotoverktyg_icon.ico', 'fotoverktyg_icon.png', 'fotoverktyg_icon.svg', 'mediaforge_logo.svg', 'mediaforge_logo_print.svg',
    'start_mediaforge.sh', 'update_release.sh',
}
MAX_RELEASE_ARCHIVE_BYTES = 80 * 1024 * 1024
MAX_RELEASE_FILE_BYTES = 40 * 1024 * 1024
MAX_RELEASE_FILES_BYTES = 100 * 1024 * 1024


# --- Minimal QR encoder (byte mode, ECC level M, versions 1-4, mask 0) ---
# Used only for the Swish donation QR code so the app needs no extra package
# and works offline. The Swish payload is short, so version 2 is enough.
_QR_ECC_PER_BLOCK = {'M': [0, 10, 16, 26, 18]}
_QR_EC_BLOCKS = {'M': [0, 1, 1, 1, 2]}
_QR_ALIGNMENT = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26]}
_QR_GF_EXP = [0] * 512
_QR_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _QR_GF_EXP[_i] = _x
    _QR_GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _QR_GF_EXP[_i] = _QR_GF_EXP[_i - 255]
del _x, _i


def _qr_gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _QR_GF_EXP[_QR_GF_LOG[a] + _QR_GF_LOG[b]]


def _qr_rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(len(result)):
            result[j] = _qr_gf_mul(result[j], root)
            if j + 1 < len(result):
                result[j] ^= result[j + 1]
        root = _qr_gf_mul(root, 0x02)
    return result


def _qr_rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _qr_gf_mul(coef, factor)
    return result


def _qr_raw_modules(ver):
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        num_align = ver // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if ver >= 7:
            result -= 36
    return result


def _qr_data_codewords(ver):
    return _qr_raw_modules(ver) // 8 - _QR_ECC_PER_BLOCK['M'][ver] * _QR_EC_BLOCKS['M'][ver]


def _qr_encode_matrix(payload_bytes):
    """Return a module matrix (list of lists of 0/1) for the payload, ECC M."""
    ver = next(v for v in range(1, 5) if len(payload_bytes) <= _qr_data_codewords(v) - 2)
    size = ver * 4 + 17
    modules = [[None] * size for _ in range(size)]
    is_function = [[False] * size for _ in range(size)]

    def set_func(r, c, val):
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = val
            is_function[r][c] = True

    def draw_finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    dist = max(abs(dr - 3), abs(dc - 3))
                    set_func(r, c, 1 if dist == 3 or dist <= 1 else 0)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)
    for i in range(8, size - 8):
        set_func(6, i, 1 if i % 2 == 0 else 0)
        set_func(i, 6, 1 if i % 2 == 0 else 0)
    centers = _QR_ALIGNMENT[ver]
    for r in centers:
        for c in centers:
            if (r, c) in ((centers[0], centers[0]), (centers[0], centers[-1]), (centers[-1], centers[0])):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    set_func(r + dr, c + dc, 1 if max(abs(dr), abs(dc)) != 1 else 0)
    for i in range(6):
        set_func(8, i, 0)
    set_func(8, 7, 0)
    set_func(8, 8, 0)
    set_func(7, 8, 0)
    for i in range(9, 15):
        set_func(14 - i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
    for i in range(8, 15):
        set_func(size - 15 + i, 8, 0)
    set_func(size - 8, 8, 1)

    # Data codewords: byte mode, terminator, padding.
    capacity_bits = _qr_data_codewords(ver) * 8
    bits = []

    def push(val, length):
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)
    push(len(payload_bytes), 8)
    for byte in payload_bytes:
        push(byte, 8)
    push(0, min(4, capacity_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    pad = 0xEC
    while len(bits) < capacity_bits:
        push(pad, 8)
        pad ^= 0xEC ^ 0x11
    data = []
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        data.append(byte)

    # Error correction and interleaving.
    num_blocks = _QR_EC_BLOCKS['M'][ver]
    ecc_len = _QR_ECC_PER_BLOCK['M'][ver]
    raw_codewords = _qr_raw_modules(ver) // 8
    num_short = num_blocks - raw_codewords % num_blocks
    short_len = raw_codewords // num_blocks
    divisor = _qr_rs_divisor(ecc_len)
    blocks = []
    k = 0
    for i in range(num_blocks):
        dat_len = short_len - ecc_len + (0 if i < num_short else 1)
        block = data[k:k + dat_len]
        k += dat_len
        blocks.append((block, _qr_rs_remainder(block, divisor)))
    codewords = []
    for i in range(max(len(b[0]) for b in blocks)):
        for dat, _ecc in blocks:
            if i < len(dat):
                codewords.append(dat[i])
    for i in range(ecc_len):
        for _dat, ecc in blocks:
            codewords.append(ecc[i])
    data_bits = []
    for byte in codewords:
        for i in range(7, -1, -1):
            data_bits.append((byte >> i) & 1)
    data_bits.extend([0] * (_qr_raw_modules(ver) - len(data_bits)))

    # Place data modules in zigzag order, mask 0.
    idx = 0
    right = size - 1
    upward = True
    while right >= 1:
        if right == 6:
            right = 5
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (right, right - 1):
                if not is_function[r][c]:
                    bit = data_bits[idx] if idx < len(data_bits) else 0
                    idx += 1
                    if (r + c) % 2 == 0:
                        bit ^= 1
                    modules[r][c] = bit
        right -= 2
        upward = not upward

    # Format information: ECC M (00), mask 0.
    fmt_data = 0 << 3 | 0
    rem = fmt_data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    fmt_bits = (fmt_data << 10 | rem) ^ 0x5412

    def get_bit(i):
        return (fmt_bits >> i) & 1

    for i in range(6):
        modules[i][8] = get_bit(i)
    modules[7][8] = get_bit(6)
    modules[8][8] = get_bit(7)
    modules[8][7] = get_bit(8)
    for i in range(9, 15):
        modules[8][14 - i] = get_bit(i)
    for i in range(8):
        modules[8][size - 1 - i] = get_bit(i)
    for i in range(8, 15):
        modules[size - 15 + i][8] = get_bit(i)
    modules[size - 8][8] = 1
    return modules


def swish_qr_payload(amount=0):
    """Standard Swish QR payload (C-format): number locked, amount and
    message editable in the Swish app (mask 6). Amount 0 = no preset."""
    amount_text = str(int(amount)) if amount else ''
    return f'C{SWISH_NUMBER};{amount_text};MediaForge;6'


def swish_qr_pixmap(amount=0, target_px=264):
    """Render the Swish QR code as a QPixmap, or None on failure."""
    try:
        matrix = _qr_encode_matrix(swish_qr_payload(amount).encode('utf-8'))
    except Exception:
        LOGGER.exception('Could not create the Swish QR code')
        return None
    border = 4
    total = len(matrix) + border * 2
    scale = max(1, target_px // total)
    image = QtGui.QImage(total * scale, total * scale, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtCore.Qt.GlobalColor.white)
    painter = QtGui.QPainter(image)
    painter.setPen(QtCore.Qt.GlobalColor.black)
    painter.setBrush(QtCore.Qt.GlobalColor.black)
    for r, row in enumerate(matrix):
        for c, val in enumerate(row):
            if val == 1:
                painter.fillRect((c + border) * scale, (r + border) * scale, scale, scale)
    painter.end()
    return QtGui.QPixmap.fromImage(image)




def is_app_owned_path(path):
    try:
        candidate = Path(path).expanduser().resolve(strict=False)
        relative = candidate.relative_to(APP_DIR)
        return bool(relative.parts)
    except (OSError, ValueError, TypeError):
        return False
def prune_archived_logs(directory, now=None):
    """Remove only our own archived application logs older than seven days."""
    cutoff = (time.time() if now is None else now) - 7 * 24 * 60 * 60
    for path in Path(directory).glob('mediaforge-*.log'):
        if not re.fullmatch(r'mediaforge-\d{4}-\d{2}-\d{2}(?:-\d+)?\.log', path.name):
            continue
        try:
            if not path.is_symlink() and path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            # Logging must remain usable if an old archive is locked.
            pass


class DailyAppLogHandler(TimedRotatingFileHandler):
    def doRollover(self):
        super().doRollover()
        prune_archived_logs(LOG_ARCHIVE_DIR)


LOGGER = logging.getLogger('fotoverktyg')
LOGGER.setLevel(logging.INFO)
try:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    # Keep existing logs available after moving them out of MediaForge_Data/.
    try:
        for legacy_log in LEGACY_LOG_DIR.glob('*.log*'):
            migrated_log = LOG_DIR / legacy_log.name
            if legacy_log.is_file() and not migrated_log.exists():
                shutil.copy2(legacy_log, migrated_log)
    except OSError:
        pass
    formatter = logging.Formatter('%(asctime)s | %(levelname)-7s | %(threadName)s | %(message)s')
    prune_archived_logs(LOG_ARCHIVE_DIR)
    handler = DailyAppLogHandler(LOG_FILE, when='midnight', interval=1, backupCount=0, encoding='utf-8')
    def archived_log_name(default_name):
        date_suffix = Path(default_name).name.rsplit('.', 1)[-1]
        archived_path = LOG_ARCHIVE_DIR / f'mediaforge-{date_suffix}.log'
        if archived_path.exists():
            archived_path = LOG_ARCHIVE_DIR / f'mediaforge-{date_suffix}-{time.time_ns()}.log'
        return str(archived_path)
    handler.namer = archived_log_name
    handler.setFormatter(formatter)
    LOGGER.addHandler(handler)
    # Error records are intentionally append-only: they are never rotated or deleted automatically.
    error_handler = logging.FileHandler(ERROR_LOG_FILE, encoding='utf-8')
    error_handler.setLevel(logging.WARNING)
    error_handler.setFormatter(formatter)
    LOGGER.addHandler(error_handler)
except OSError:
    LOGGER.addHandler(logging.NullHandler())
LOGGER.info('Applikationen startar')

from PyQt6 import QtCore, QtGui, QtWidgets, QtPrintSupport, QtNetwork
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

Image.MAX_IMAGE_PIXELS = 150_000_000
PHOTO = {'.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.bmp'}
MEDIA = PHOTO | {'.heic', '.heif', '.dng', '.cr2', '.cr3', '.nef', '.arw', '.raf', '.orf', '.rw2', '.mp4', '.mov', '.m4v', '.avi', '.mkv', '.mts', '.m2ts', '.ts', '.webm', '.wmv', '.3gp', '.mpeg', '.mpg', '.mxf', '.gif'}
VIDEO = {'.mp4', '.mov', '.m4v', '.avi', '.mkv', '.mts', '.m2ts', '.ts', '.webm', '.wmv', '.3gp', '.mpeg', '.mpg', '.mxf'}
VIEWER_IMAGE_EXTENSIONS = PHOTO | {'.gif', '.heic', '.heif', '.avif', '.svg'}
VIEWER_MIME_TYPES = (
    'image/jpeg', 'image/png', 'image/gif', 'image/bmp', 'image/tiff', 'image/webp',
    'image/heic', 'image/heif', 'image/avif', 'image/svg+xml',
)
SIMPLE_TAB_KEYS = {'Bildförbättring', 'Fotoredigerare', 'Bildbibliotek', 'Videokonvertering', 'Dubblettfinnare', 'Aktivitetslogg'}
AUDIO_FILE_EXTENSIONS = {'.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wma', '.aiff', '.aif'}
IMAGE_COLOR_PROFILES = {'sRGB': 'SRgb', 'Display P3': 'DisplayP3', 'Adobe RGB (1998)': 'AdobeRgb'}
UI_TRANSLATIONS = {'Rensa åtgärdade fel…': 'Clear resolved errors…',
 'Rensa felloggen': 'Clear error log',
 'Har alla fel i felloggen åtgärdats? Hela felloggen rensas.': 'Have all errors in the error log been resolved? The entire error log will be cleared.',
 'Automatisk uppdatering kl. 00:00': 'Automatic update at 00:00',
 'Uppdatering är spärrad på main, master och frikopplade arbetskopior.': 'Updates are blocked on main, master and detached working copies.',
 'MEDIAFORGE': 'MEDIAFORGE',
 'Photo & Video Toolkit · Ett komplett arbetsflöde för foto och video – originalen förblir orörda.': 'Photo '
                                                                                                     '& '
                                                                                                     'Video '
                                                                                                     'Toolkit '
                                                                                                     '· A '
                                                                                                     'complete '
                                                                                                     'workflow '
                                                                                                     'for '
                                                                                                     'photos '
                                                                                                     'and '
                                                                                                     'video; '
                                                                                                     'originals '
                                                                                                     'stay '
                                                                                                     'untouched.',
 'Arbetsläge:': 'Workspace mode:',
 'Flikar': 'Tabs',
 'Verktyg': 'Tools',
 'Alla': 'All',
 'Foto': 'Photo',
 'Video': 'Video',
 'Språk:': 'Language:',
 'Svenska': 'Swedish',
 'Engelska': 'English',
 'Välj källmapp…': 'Choose source folder…',
 'Välj arkivmapp…': 'Choose archive folder…',
 'Bearbeta mappjobb…': 'Process folder job…',
 'Beräkna tid och diskutrymme': 'Estimate time and disk space',
 'Beräkning av tid och diskutrymme': 'Time and disk space estimate',
 'Okänt': 'Unknown',
 'Jobbet avbröts': 'Job cancelled',
 'Varning: uppskattat utrymme överstiger ledigt utrymme': 'Warning: estimated space exceeds available disk space',
 'Välj källmapp och beräkna förhandsuppskattning av filer, diskutrymme och återstående tid.': 'Choose a source folder and calculate a preview of file count, disk space and remaining time.',
 'Filer: {count} · Indata: {input_size} · Beräknat utrymme: ca {required_size} · Ledigt på målenheten: {free_space} · {eta}': 'Files: {count} · Input: {input_size} · Estimated space: approx. {required_size} · Free on destination drive: {free_space} · {eta}',
 'Utrymmet uppskattas från källfilernas storlek. I överskrivningsläge behövs tillfälligt ungefär storleken på den största filen; bearbetning kan ändra resultatstorleken. Tidsprognosen bygger på uppmätt hastighet under det aktuella jobbet.': 'Space is estimated from source file sizes. Overwrite mode temporarily needs about the size of the largest file; processing can change output sizes. The time estimate uses measured throughput from the current job.',
 'Tidsprognos visas efter första filen': 'Time estimate appears after the first file',
 'Beräknad återstående tid: {duration}': 'Estimated time remaining: {duration}',
 'Jobbet är klart': 'Job complete',
 'Tangentbordsgenvägar': 'Keyboard shortcuts',
 'Tangentbordsgenvägar…': 'Keyboard shortcuts…',
 'Dessa genvägar fungerar i hela appen.': 'These shortcuts work throughout the app.',
 'Genväg': 'Shortcut',
 'Åtgärd': 'Action',
 'Välj arkivmapp': 'Choose archive folder',
 'Starta mappjobbet': 'Start the folder job',
 'Växla flik': 'Switch tab',
 'Välj en av de första nio synliga flikarna': 'Select one of the first nine visible tabs',
 'Visa denna lista': 'Show this list',
 '{modifier}+O väljer källmapp; {modifier}+Shift+O väljer arkivmapp; {modifier}+Enter startar mappjobbet; F1 öppnar hjälp; {modifier}+Q avslutar. Ctrl+Tab och Ctrl+Shift+Tab växlar flik. {modifier}+1–9 väljer en av de första nio synliga flikarna.': '{modifier}+O selects the source folder; {modifier}+Shift+O selects the archive folder; {modifier}+Enter starts the folder job; F1 opens help; {modifier}+Q exits. Ctrl+Tab and Ctrl+Shift+Tab switch tabs. {modifier}+1–9 selects one of the first nine visible tabs.',
 'Välj flik': 'Select tab',
 'Flik {index}': 'Tab {index}',
 'Snabbinställning:': 'Preset:',
 'Manuell (anpassa själv)': 'Manual (custom)',
 'Webbpublicering · 1×': 'Web publishing · 1×',
 'Sociala medier · 2×': 'Social media · 2×',
 'Arkiv · ingen bildförbättring': 'Archive · no image enhancement',
 'Välj en bildförinställning och justera sedan inställningarna vid behov.': 'Choose an image preset, then adjust the settings as needed.',
 'Webb · mindre fil': 'Web · smaller file',
 'Sociala medier · 1080p': 'Social media · 1080p',
 'Arkiv · full upplösning': 'Archive · full resolution',
 'Välj en videoförinställning och justera sedan inställningarna vid behov.': 'Choose a video preset, then adjust the settings as needed.',
 'Förinställning för bildförbättring': 'Image enhancement preset',
 'Förinställning för videokonvertering': 'Video conversion preset',
 'MediaForge för bearbetning av foto och video': 'MediaForge for photo and video processing',
 'Huvudmeny': 'Main menu',
 'Arbetsflikar': 'Tool tabs',
 'Använd piltangenterna eller Ctrl+Tab för att växla mellan synliga verktygsflikar.': 'Use the arrow keys or Ctrl+Tab to move between visible tool tabs.',
 'Flikraden': 'Tab bar',
 'Logg': 'Log',
 'Mappjobb-logg': 'Folder job log',
 'Logg för {tool}': '{tool} log',
 'Använd vänster/höger piltangent för att justera värdet.': 'Use the left/right arrow keys to adjust the value.',
 'Nästa steg:': 'Next step:',
 'Frigör diskutrymme eller välj en annan målmapp med mer ledigt utrymme och försök igen.': 'Free disk space or choose another destination with more available space, then retry.',
 'Stäng program som kan ha filen öppen, kontrollera skrivbehörighet och välj vid behov en annan målmapp.': 'Close programs that may have the file open, check write permissions, and choose another destination if needed.',
 'Stäng andra tunga program eller bearbeta färre filer åt gången och försök igen.': 'Close other resource-intensive programs or process fewer files at a time, then retry.',

 'Kontrollera att källfilen fortfarande finns och går att läsa; kör sedan om skanningen eller jobbet.': 'Check that the source file still exists and is readable, then rescan or rerun the job.',
 'Kontrollera att FFmpeg/ffprobe finns installerat och är tillgängligt via PATH, eller välj dess mapp under Verktyg → Externa verktyg…': 'Check that FFmpeg/ffprobe is installed and available on PATH, or choose its folder under Tools → External tools…',
 'Kontrollera att filen inte är skadad och att formatet stöds; prova en annan fil eller uppdatera FFmpeg via systemets vanliga metod.': 'Check that the file is not damaged and that its format is supported; try another file or update FFmpeg using your usual system method.',
 'Kontrollera internetanslutningen och försök igen; servern kan också begränsa eller tillfälligt neka hämtningen.': 'Check the internet connection and retry; the server may also be limiting or temporarily rejecting the download.',
 'Kontrollera att källfilens format stöds och att nödvändigt stöd för HEIC/HEIF/AVIF är tillgängligt.': 'Check that the source format is supported and that HEIC/HEIF/AVIF support is available when needed.',
 'Välj en annan målfil eller målmapp, eller slå på ersättning om du avsiktligt vill skriva över en befintlig kopia.': 'Choose another output file or folder, or enable replacement if you intentionally want to overwrite an existing copy.',
 'Använd Verktyg → Kontrollera/installera Python-tillägg… och kontrollera felloggen om paketet fortfarande saknas.': 'Use Tools → Check/install Python packages… and review the error log if the package is still missing.',
 'Kontrollera källfilen och målmappen. Detaljer finns i Logs/errors.log om felet kvarstår.': 'Check the source file and destination folder. Details are in Logs/errors.log if the error persists.',

 'Bildförbättring': 'Photo enhancement',
 'Datum & EXIF': 'Date & EXIF',
 'Bildoptimering': 'Image optimization',
 'Videokonvertering': 'Video conversion',
 '💿 Skapa musik-DVD': '💿 Create music DVD',
 'Aktivitetslogg': 'Activity log',
 'Webbbilder → JPEG': 'Web images → JPEG',
 'Blocket → JPEG': 'Blocket → JPEG',
 'AVIF/HEIC → JPEG': 'AVIF/HEIC → JPEG',
 'Fotoredigerare': 'Photo editor',
 'Öppna ett foto. Dra över förhandsvisningen för att markera ett område att beskära, korrigera röda ögon eller sudda ut.': 'Open a photo. Drag over the preview to select an area to crop, correct red-eye, or blur.',
 'Positiva värden roterar moturs; negativa värden roterar medurs.': 'Positive values rotate counter-clockwise; negative values rotate clockwise.',

 'Räta upp (grader)': 'Straighten (degrees)',
 'Räta upp': 'Straighten',
 'Ta bort röda ögon i markering': 'Remove red-eye in selection',
 'Gör markering suddig (valfritt)': 'Blur selection (optional)',
 'Välj ett område i bilden först.': 'Select an area in the image first.',
 'Markera ett litet område runt de röda ögonen.': 'Select a small area around the red eyes.',
 'Markera området som ska suddas ut.': 'Select the area to blur.',
 'Röda ögon korrigerade:': 'Red-eye corrected:',
 'Område suddat ut:': 'Area blurred:',
 'Horisonten justerad {angle}°:': 'Horizon adjusted by {angle}°:',
 'Sök i hjälpen…': 'Search help…',
 'Ingen hjälptext matchar sökningen.': 'No help text matches your search.',
        'Guide steg {current} av {total}': 'Guide step {current} of {total}',
        'Guiden visar hur du hittar ett verktyg, väljer material och följer ett jobb. Den startar inget jobb och ändrar inga filer.': 'This guide shows how to find a tool, choose media, and follow a job. It does not start a job or change files.',
        'Interaktiv guide…': 'Interactive guide…',
 'Välkommen till MediaForge': 'Welcome to MediaForge',
 'Välj arbetsläge och verktyg': 'Choose a mode and tool',
 'Välj indata och utdata': 'Choose input and output',
 'Granska inställningar och starta': 'Review settings and start',
 'Följ resultatet och kontrollera loggen': 'Follow progress and review the log',
 'Stäng guiden': 'Finish guide',
 'Öppna valt verktyg': 'Open selected tool',
 'Välj Foto, Video eller Alla högst upp. Flikar kan visas och döljas från Visa → Flikar.': 'Choose Photo, Video, or All at the top. Show or hide tabs from View → Tabs.',
 'Välj en lämplig flik. Bildbibliotek och fotoredigerare öppnar källor utan att ändra dem. Bearbetningsverktyg skapar resultatkopior om inte ett särskilt läge säger annat.': 'Choose a suitable tab. The photo library and editor open sources without changing them. Processing tools create output copies unless a specific mode says otherwise.',
 'Välj en fil eller mapp och granska målplatsen. Kontrollera att det finns tillräckligt med utrymme innan ett stort jobb.': 'Choose a file or folder and review the destination. Check available space before a large job.',
 'Kontrollera format, kvalitet och metadataalternativ. Kör ett litet jobb först om du är osäker på resultatet.': 'Check format, quality, and metadata options. Try a small job first if you are unsure about the result.',
 'Följ förloppet och läs aktivitetsloggen. Fel visar ofta ett förslag på nästa steg; avbrutna original ska förbli orörda.': 'Follow progress and read the activity log. Errors often include a suggested next step; source originals should remain untouched.',
 'Kontrollera/installera Python-tillägg…': 'Check/install Python packages…',
 'Visa MediaForge i Utforskaren (högerklicksmeny)': 'Add MediaForge to File Explorer (right-click menu)',
 'Registrera MediaForge som bildvisare': 'Register MediaForge as an image viewer',
 'Standardprogram ändras inte. Välj MediaForge manuellt i operativsystemets inställningar.': 'The default app is not changed. Choose MediaForge manually in your operating system settings.',
 'Håll datorn vaken under jobb': 'Keep the computer awake during jobs',
 'Bevaka källmappen och fråga innan nya filer behandlas': 'Watch the source folder and ask before processing new files',
 'MediaForge bevakar källmappen. Nya filer bearbetas aldrig utan bekräftelse.': 'MediaForge is watching the source folder. New files are never processed without confirmation.',
 'Hittade {count} nya mediefiler i den bevakade mappen. Vill du bearbeta bara dessa filer nu?': 'Found {count} new media files in the watched folder. Process only these files now?',
 'Bevakningen kunde inte startas: {error}': 'Could not start watching: {error}',
 'Bevakningen av källmappen är avstängd.': 'Source folder watching is off.',
 'Välj en giltig källmapp innan du aktiverar bevakning.': 'Choose a valid source folder before enabling watch mode.',
 'Nya filer hittades': 'New files found',
 'Mappbevakning': 'Folder watch',
 'Den bevakade källmappen finns inte längre.': 'The watched source folder no longer exists.',
 'Inga nya filer': 'No new files',
 'Inga av de nya filerna kan bearbetas med de valda inställningarna.': 'None of the new files can be processed with the current settings.',
 'Efter bearbetning': 'After processing',
 'Behåll vald mappstruktur': 'Keep the selected folder structure',
 'Sortera i Bilder och Videor': 'Organize into Images and Videos',
 'Arbetsflöde: bearbeta och sortera resultaten i Bilder/Videor.': 'Workflow: process, then organize results into Images/Videos.',
 'Uppdatera alla Python-paket (starta om)…': 'Update all Python packages (restart)…',
    'Sök tyst efter nya versioner (2 ggr/dygn)': 'Silently check for updates twice a day',
    'Installerar release…': 'Installing release…',
    'Bearbetar %p% (%v/%m)': 'Processing %p% (%v/%m)',
    'Klart · %p% (%v/%m)': 'Done · %p% (%v/%m)',
    'Avbrutet · %p% (%v/%m)': 'Cancelled · %p% (%v/%m)',
    'Bearbetning klar': 'Processing complete',
    'Bearbetning avbruten': 'Processing cancelled',
    'Mappbearbetningen är klar för {total} filer. Kontrollera loggen för eventuella FEL, DELVIS eller HOPPADES ÖVER.': 'Folder processing is complete for {total} files. Check the log for any errors, partial results, or skipped files.',
    'Mappbearbetningen avbröts efter {done} av {total} filer. Kontrollera loggen.': 'Folder processing was cancelled after {done} of {total} files. Check the log.',
    'Ny GitHub-release {tag} finns tillgänglig ({local} → {remote}). Uppdatera nu? Appen startas om automatiskt efteråt.': 'A new GitHub release {tag} is available ({local} → {remote}). Update now? The app will restart automatically afterwards.',
    'Filer som ändrats:': 'Changed files:',
    '… och {count} till': '… and {count} more',
    'Commit-ID:t skiljer sig, men inga filer innehåller ändringar.': 'The commit ID differs, but the file contents are unchanged.',
    'Uppdateringen misslyckades. MediaForge startas inte om.': 'The update failed. MediaForge will not restart.',
    'Uppdateringskontrollen kunde inte genomföras.': 'The update check could not be completed.',
 'Uppdatering kräver en ren Git-kopia av MediaForge.': 'Updating requires a clean Git checkout of MediaForge.',
 'Den lokala grenen skiljer sig från releasen. Uppdateringen kan inte installeras säkert.': 'This branch differs from the release. Updating switches this working copy to the release tag in detached-HEAD mode. Your current branch and its commits are preserved.',
 'Detta stänger MediaForge och uppdaterar paketen i den gemensamma Python-installationen för ditt användarkonto. Andra program som använder samma Python kan också påverkas. Fortsätta?': 'This closes MediaForge and updates packages in the shared Python installation for your user account. Other programs using the same Python may also be affected. Continue?',
 'Sök efter uppdatering…': 'Check for updates…',
 'Detta stänger MediaForge och försöker uppdatera befintlig system-Python via systemets pakethanterare. En ny Python installeras inte. Fortsätta?': 'This will close MediaForge and try to update the existing system Python through its system package manager. No new Python runtime will be installed. Continue?',
 'Söker efter senaste release…': 'Checking for the latest release…',
 'MediaForge är redan uppdaterat.': 'MediaForge is already up to date.',
 'Kan inte uppdatera säkert eftersom den lokala grenen inte kan snabbspolas till releasen.': 'Cannot update safely because the local branch cannot fast-forward to the release.',
 'Git-arbetskopian innehåller ändringar. Spara, stash:a eller återställ dem innan uppdatering.': 'The Git worktree is not clean. Commit, stash, or discard changes before updating.',
 'Uppdatering tillgänglig: {local} → {remote}. Uppdatera nu? Endast snabbspolning tillåts.': 'Update available: {local} → {remote}. Update now? Only a fast-forward update is allowed.',
 'Uppdateringen är klar. Starta om MediaForge för att använda den nya versionen.': 'Update complete. Restart MediaForge to use the updated code.',
 'GitHub-uppdateringen misslyckades:': 'GitHub release update failed:',
 'Git saknas i PATH och uppdateraren kan därför inte verifiera arbetskopian. Installera Git eller använd en källkodsinstallation utan .git-mapp.': 'Git is not available in PATH, so the updater cannot verify this checkout. Install Git or use a source-archive installation without a .git folder.',
 'Git saknas i den här installationen. Endast appfiler ersätts; inställningar och användardata lämnas kvar. En tillfällig säkerhetskopia tas bort efter verifierad uppdatering.': 'Git is not installed in this copy. Only application files will be replaced; settings and user data are kept. A temporary backup is removed after the update is verified.',
 'Python-uppdatering' : 'Python update',
 'GitHub-uppdatering': 'GitHub update',
    'Den här kopian är redan nyare än senaste releasen ({tag}).': 'This checkout is already newer than the latest release ({tag}).',
    'MediaForge har redan senaste releasen ({tag}).': 'MediaForge already has the latest release ({tag}).',
 'En terminalemulator krävs för att uppdatera Python på Linux. Kör start_mediaforge.sh från en terminal.': 'A terminal emulator is required to update Python on this Linux system. Run start_mediaforge.sh from a terminal.',
 'Stöd utvecklingen · Donationer': 'Support development · Donate',
 'Stöd MediaForge': 'Support MediaForge',
 'MediaForge är och förblir gratis att använda — för alla. Ingen reklam, inga prenumerationer och inga låsta funktioner. Vill du hjälpa till att hålla utvecklingen igång kan du skicka en frivillig gåva via Swish, Ko-fi eller PayPal med valfritt belopp. Varje bidrag går direkt till fortsatt utveckling av appen. Tack för ditt stöd!': 'MediaForge is and will remain free to use — for everyone. No ads, no subscriptions, and no locked features. If you want to help keep development going, you can send an optional contribution via Swish, Ko-fi, or PayPal — any amount. Every contribution goes directly to continued development of the app. Thank you for your support!',
 'Skanna QR-koden med Swish-appen, välj valfritt belopp och bekräfta.': 'Scan the QR code with the Swish app, choose any amount, and confirm.',
 'Välj belopp (valfritt)': 'Choose amount (optional)',
 'Eget…': 'Custom…',
 'Skriv ett eget belopp': 'Enter a custom amount',
 'Skanna QR-koden med Swish-appen. Beloppet {amount} kr är förifyllt men går att ändra.': 'Scan the QR code with the Swish app. The amount {amount} SEK is pre-filled but can be changed.',
 'Swish-numret och betalningslänkarna är fast inställda av utvecklaren och kan inte ändras i appen. Swish-numret visas inte i klartext.': 'The Swish number and payment links are fixed by the maintainer and cannot be changed in the app. The Swish number is not shown in plain text.',
 'Öppna Ko-fi': 'Open Ko-fi',
 'Öppna PayPal': 'Open PayPal',
 'Betalsidan kunde inte öppnas.': 'The payment page could not be opened.',
 'Öppna Swish': 'Open Swish',
 'Externa verktyg…': 'External tools…',
 'Externa verktyg': 'External tools',
 'Välj mapp för varje verktyg, eller lämna fältet tomt för att använda PATH. Inställningarna sparas automatiskt.': 'Choose a folder for each tool, or leave the field empty to use PATH. Settings are saved automatically.',
 'Mapp': 'Folder',
 'Status': 'Status',
 'Via PATH': 'Via PATH',
 'Hittad: {path}': 'Found: {path}',
 'Via PATH: {path}': 'Via PATH: {path}',
 'Hittade inte {exe} i den valda mappen.': 'Did not find {exe} in the chosen folder.',
 'ISO-verktyg (xorriso/genisoimage/mkisofs)': 'ISO tools (xorriso/genisoimage/mkisofs)',
 'Swish-QR-kod': 'Swish QR code',
 'Swish-länken kunde inte öppnas.': 'The Swish link could not be opened.',
 'Swish-QR-koden kunde inte skapas.': 'The Swish QR code could not be created.',
 'Licens och användningsrättigheter': 'License and usage rights',
 'MediaForge använder MIT-licensen. Du får använda, kopiera, ändra och distribuera appen, även privat och kommersiellt, om upphovsrätts- och licenstexten följer med. Programvaran tillhandahålls utan garanti.': 'MediaForge is licensed under the MIT License. You may use, copy, modify, and distribute the app, including for private and commercial purposes, provided the copyright and license notice are included. The software is provided without warranty.',
 'Fullständig MIT-licenstext': 'Full MIT license text',
 'Licensfilen LICENSE kunde inte läsas.': 'The LICENSE file could not be read.',
 'Förstora, förbättra färger och skärp foton. Video kopieras utan bildförbättring.': 'Enlarge, enhance '
                                                                                     'colors and sharpen '
                                                                                     'photos. Videos are '
                                                                                     'copied without image '
                                                                                     'enhancement.',
 'Förbättra bilder (annars kopieras de oförändrade)': 'Enhance images (otherwise copy unchanged)',
 'Förstoring': 'Scale',
 'Skärpa': 'Sharpness',
 'Färgstyrka': 'Color',
 'Klarhet/kontrast': 'Clarity/contrast',
 'Behåll befintlig EXIF vid export (kan innehålla GPS/programnamn)': 'Keep existing EXIF on export (may '
                                                                     'include GPS/software name)',
 'Lägg till vattenstämpel': 'Add watermark',
 'Före/efter…': 'Before/after…',
 'Före/efter-jämförelse': 'Before/after comparison',
 'Före (original)': 'Before (original)',
 'Förhandsvisning med aktuell skärpa, färg och klarhet; export kan skilja sig i full storlek.': 'Preview using current sharpness, colour and clarity; the full-size export may differ.',
 'Efter (förbättrad)': 'After (enhanced)',
 'Kunde inte skapa förbättrad version': 'Could not create enhanced version',
 'Text': 'Text',
 'Placering': 'Position',
 'Nere höger': 'Bottom right',
 'Nere vänster': 'Bottom left',
 'Upp höger': 'Top right',
 'Upp vänster': 'Top left',
 'Mitt': 'Center',
 'Opacitet': 'Opacity',
 'Sätt samma datum på alla filer': 'Set the same date for all files',
 'Flytta varje fils befintliga datum': 'Shift each file’s existing date',
 'Ändra EXIF/video-datum': 'Change EXIF/video date',
 'Ändra filens tidsstämpel (skapad där det stöds)': 'Change file timestamps (creation time where supported)',
 'Ta bort programnamn i metadata': 'Remove software name from metadata',
 'Radera ALL befintlig EXIF/metadata (datum skrivs tillbaka om valt)': 'Remove ALL existing EXIF/metadata '
                                                                       '(date is restored if selected)',
 'ExifTool rekommenderas för HEIC, PNG, RAW och video. Utan det krävs piexif för JPEG/TIFF.': 'ExifTool is '
                                                                                              'recommended '
                                                                                              'for HEIC, '
                                                                                              'PNG, RAW and '
                                                                                              'video. '
                                                                                              'Without it, '
                                                                                              'piexif is '
                                                                                              'required for '
                                                                                              'JPEG/TIFF.',
 'Mappjobb — kopior i arkivmappen': 'Folder job — copies in archive folder',
 'Mappjobb — rensade kopior i källmappen': 'Folder job — cleaned copies in source folder',
 'Mappjobb — skriv över originalen': 'Folder job — overwrite originals',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Originalen lämnas orörda; kopior sparas i arkivmappen.': 'All supported image and video files in the source folder are processed. Originals are untouched; copies are saved in the archive folder.',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Rensade kopior sparas bredvid källfilerna med suffixet _rensad.': 'All supported image and video files in the source folder are processed. Cleaned copies are saved beside the sources with the _rensad suffix.',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Original ersätts först när en tillfällig kopia har rensats klart.': 'All supported image and video files in the source folder are processed. Originals are replaced only after a temporary copy has been cleaned successfully.',
 '⚙️ Bearbeta alla filer i mappen': '⚙️ Process all files in folder',
 'Rensa metadata och skriv över alla filer…': 'Clean metadata and overwrite all files…',
 'Filer och arkiv (originalen ändras aldrig)': 'Files and archive (originals are never changed)',
 'Källmapp': 'Source folder',
 'Arkivmapp': 'Archive folder',
 '📁 Välj…': '📁 Browse…',
 'Undermappar': 'Subfolders',
 'Bevara mappstruktur': 'Preserve folder structure',
 'Skriv över arkivfiler': 'Overwrite archive files',
 'Ljust/mörkt tema': 'Light/dark theme',
 'Exportera logg': 'Export log',
 'Bearbeta kopior': 'Process copies',
 '⏹ Avbryt': '⏹ Cancel',
 'Starta automatiskt vid inloggning': 'Start automatically at sign-in',
 '📁 Välj mapp…': '📁 Choose folder…',
 'Ta med undermappar': 'Include subfolders',
 'Rensa EXIF/metadata (GPS, kameradata m.m.)': 'Remove EXIF/metadata (GPS, camera data, etc.)',
 'Bildmapp': 'Image folder',
 'Spara kopior i': 'Save copies to',
 'Importera en hel mapp och skapa optimerade kopior. Originalen ändras aldrig.': 'Import an entire folder '
                                                                                 'and create optimized '
                                                                                 'copies. Originals are '
                                                                                 'never changed.',
 'JPG kopieras utan omkodning för att bevara bildkvaliteten; PNG/TIFF optimeras förlustfritt och WEBP kodas förlustfritt.': 'JPG '
                                                                                                                            'files '
                                                                                                                            'are '
                                                                                                                            'copied '
                                                                                                                            'without '
                                                                                                                            're-encoding '
                                                                                                                            'to '
                                                                                                                            'preserve '
                                                                                                                            'quality; '
                                                                                                                            'PNG/TIFF '
                                                                                                                            'are '
                                                                                                                            'optimized '
                                                                                                                            'losslessly '
                                                                                                                            'and '
                                                                                                                            'WEBP '
                                                                                                                            'uses '
                                                                                                                            'lossless '
                                                                                                                            'encoding.',
 'OBS: För JPG bevaras den ursprungliga bildströmmen, så storleken minskar främst genom att metadata rensas. PNG/TIFF kan bli mindre genom förlustfri optimering.': 'Note: '
                                                                                                                                                                    'JPG '
                                                                                                                                                                    'image '
                                                                                                                                                                    'data '
                                                                                                                                                                    'is '
                                                                                                                                                                    'preserved, '
                                                                                                                                                                    'so '
                                                                                                                                                                    'size '
                                                                                                                                                                    'reduction '
                                                                                                                                                                    'mainly '
                                                                                                                                                                    'comes '
                                                                                                                                                                    'from '
                                                                                                                                                                    'removing '
                                                                                                                                                                    'metadata. '
                                                                                                                                                                    'PNG/TIFF '
                                                                                                                                                                    'may '
                                                                                                                                                                    'shrink '
                                                                                                                                                                    'through '
                                                                                                                                                                    'lossless '
                                                                                                                                                                    'optimization.',
 '⚡ Optimera bildmapp': '⚡ Optimize image folder',
 'Konvertera en mapp med videor till MP4/H.264 med FFmpeg. Källfilerna lämnas orörda.': 'Convert a folder of '
                                                                                        'videos to MP4/H.264 '
                                                                                        'with FFmpeg. Source '
                                                                                        'files remain '
                                                                                        'untouched.',
 'Videomapp': 'Video folder',
 'Högsta upplösning': 'Maximum resolution',
 'Kvalitet (CRF; lägre = bättre/större)': 'Quality (CRF; lower = better/larger)',
 'Kräver FFmpeg i PATH. Kodning använder H.264/AAC och kan minska filstorlek, men är en omkodning med viss kvalitetsförlust.': 'Requires '
                                                                                                                               'FFmpeg '
                                                                                                                               'in '
                                                                                                                               'PATH. '
                                                                                                                               'H.264/AAC '
                                                                                                                               'encoding '
                                                                                                                               'can '
                                                                                                                               'reduce '
                                                                                                                               'file '
                                                                                                                               'size, '
                                                                                                                               'but '
                                                                                                                               're-encoding '
                                                                                                                               'may '
                                                                                                                               'reduce '
                                                                                                                               'quality.',
 '🔄 Konvertera videomapp till MP4': '🔄 Convert video folder to MP4',
 'Samla musikfiler i en DVD-5-kompatibel mapp och skapa en ISO-avbildning om ett ISO-verktyg finns installerat.': 'Collect '
                                                                                                                  'music '
                                                                                                                  'files '
                                                                                                                  'in '
                                                                                                                  'a '
                                                                                                                  'DVD-5-compatible '
                                                                                                                  'folder '
                                                                                                                  'and '
                                                                                                                  'create '
                                                                                                                  'an '
                                                                                                                  'ISO '
                                                                                                                  'image '
                                                                                                                  'if '
                                                                                                                  'an '
                                                                                                                  'ISO '
                                                                                                                  'tool '
                                                                                                                  'is '
                                                                                                                  'installed.',
 'Detta är en data-DVD med musikfiler – inte en DVD-Video för alla DVD-spelare. Välj/bränn ISO som skivavbildning, eller bränn mappen som data-DVD.': 'This '
                                                                                                                                                      'is '
                                                                                                                                                      'a '
                                                                                                                                                      'data '
                                                                                                                                                      'DVD '
                                                                                                                                                      'containing '
                                                                                                                                                      'music '
                                                                                                                                                      'files, '
                                                                                                                                                      'not '
                                                                                                                                                      'a '
                                                                                                                                                      'DVD-Video '
                                                                                                                                                      'for '
                                                                                                                                                      'all '
                                                                                                                                                      'DVD '
                                                                                                                                                      'players. '
                                                                                                                                                      'Burn '
                                                                                                                                                      'the '
                                                                                                                                                      'ISO '
                                                                                                                                                      'as '
                                                                                                                                                      'a '
                                                                                                                                                      'disc '
                                                                                                                                                      'image, '
                                                                                                                                                      'or '
                                                                                                                                                      'burn '
                                                                                                                                                      'the '
                                                                                                                                                      'folder '
                                                                                                                                                      'as '
                                                                                                                                                      'a '
                                                                                                                                                      'data '
                                                                                                                                                      'DVD.',
 'Musikmapp': 'Music folder',
 'Utmatningsmapp': 'Output folder',
 'Ta med undermappar (filer samlas i skivans rot)': 'Include subfolders (files are placed in the disc root)',
 'Stödjer MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WMA och AIFF. DVD-5 rymmer cirka 4,7 GB.': 'Supports MP3, '
                                                                                          'WAV, FLAC, M4A, '
                                                                                          'AAC, OGG, OPUS, '
                                                                                          'WMA and AIFF. A '
                                                                                          'DVD-5 holds about '
                                                                                          '4.7 GB.',
 'Händelser från alla flikar sparas också automatiskt till en roterande loggfil.': 'Events from all tabs are '
                                                                                   'also saved automatically '
                                                                                   'to a rotating log file.',
 'Exportera hela loggen…': 'Export full log…',
 'Direkta HTTPS-länkar till bildfiler. En länk per rad; stöder JPG, PNG, WEBP, AVIF och HEIC.': 'Direct '
                                                                                                'HTTPS links '
                                                                                                'to image '
                                                                                                'files. One '
                                                                                                'link per '
                                                                                                'line; '
                                                                                                'supports '
                                                                                                'JPG, PNG, '
                                                                                                'WEBP, AVIF '
                                                                                                'and HEIC.',
 'Basmapp:': 'Base folder:',
 'Bilderna sparas som JPEG i undermappen “Direkta bilder” i vald basmapp.': 'Images are saved as JPEG in a '
                                                                            '“Direct images” subfolder in '
                                                                            'the selected base folder.',
 'JPEG-kvalitet': 'JPEG quality',
 'Hämta webbbilder som JPEG': 'Download web images as JPEG',
 'Klistra in Blocket-annonser från /mobility/item/ eller /recommerce/forsale/item/, en per rad. Varje annons får en mapp med sin titel.': 'Paste '
                                                                                                                                          'Blocket '
                                                                                                                                          'ad '
                                                                                                                                          'links '
                                                                                                                                          '(/mobility/item/ '
                                                                                                                                          'or '
                                                                                                                                          '/recommerce/forsale/item/), '
                                                                                                                                          'one '
                                                                                                                                          'per '
                                                                                                                                          'line. '
                                                                                                                                          'Each '
                                                                                                                                          'ad '
                                                                                                                                          'gets '
                                                                                                                                          'a '
                                                                                                                                          'folder '
                                                                                                                                          'named '
                                                                                                                                          'after '
                                                                                                                                          'its '
                                                                                                                                          'title.',
 'Spara i:': 'Save to:',
 'Använd bara bilder du har rätt att spara/använda. Ingen inloggning eller åtkomstspärr kringgås.': 'Only '
                                                                                                    'download '
                                                                                                    'images '
                                                                                                    'you '
                                                                                                    'have '
                                                                                                    'permission '
                                                                                                    'to use. '
                                                                                                    'The app '
                                                                                                    'does '
                                                                                                    'not '
                                                                                                    'bypass '
                                                                                                    'logins '
                                                                                                    'or '
                                                                                                    'access '
                                                                                                    'restrictions.',
 'Hämta alla galleribilder som JPEG': 'Download all gallery images as JPEG',
 'Lägg till bilder…': 'Add images…',
 'Rensa listan': 'Clear list',
 '🖼️ Konvertera till JPEG': '🖼️ Convert to JPEG',
 'Avbryt konvertering': 'Cancel conversion',
 'Konvertera AVIF, HEIC och HEIF till JPEG. Originalfilerna sparas oförändrade.': 'Convert AVIF, HEIC and '
                                                                                  'HEIF to JPEG. Original '
                                                                                  'files remain untouched.',
 'Spara JPEG-kopior i:': 'Save JPEG copies to:',
 'Bevara EXIF och färgprofil (kan innehålla GPS)': 'Keep EXIF and color profile (may include GPS)',
 'Genomskinliga områden får vit bakgrund. Samma filnamn får automatiskt nytt löpnummer.': 'Transparent areas '
                                                                                          'get a white '
                                                                                          'background. '
                                                                                          'Duplicate '
                                                                                          'filenames receive '
                                                                                          'an automatic '
                                                                                          'number.',
 'Öppna ett foto. Dra över förhandsvisningen för att markera ett område att klippa ut.': 'Open a photo. Drag '
                                                                                         'on the preview to '
                                                                                         'select an area to '
                                                                                         'crop.',
 'Spara kopia använder förstoring, skärpa, färg och klarhet från fliken Bildförbättring. Originalet påverkas inte.': 'Save '
                                                                                                                     'Copy '
                                                                                                                     'uses '
                                                                                                                     'scale, '
                                                                                                                     'sharpness, '
                                                                                                                     'color '
                                                                                                                     'and '
                                                                                                                     'clarity '
                                                                                                                     'from '
                                                                                                                     'Photo '
                                                                                                                     'Enhancement. '
                                                                                                                     'The '
                                                                                                                     'original '
                                                                                                                     'is '
                                                                                                                     'not '
                                                                                                                     'affected.',
 'Dra en mapp hit eller välj mapp…': 'Drop a folder here or choose one…',
 'Välj mapp med bilder…': 'Choose image folder…',
 'Välj mapp med videor…': 'Choose video folder…',
 'Välj mapp med musik…': 'Choose music folder…',
 'Välj en basmapp; varje annons får en undermapp med sin titel': 'Choose a base folder; each ad gets a '
                                                                 'subfolder named after its title',
 '1× (bara färg/skärpa)': '1× (color/sharpness only)',
 '+ Lägg till': '+ Add',
 '− Dra ifrån': '− Subtract',
 'Behåll originalstorlek': 'Keep original size',
 '1080p': '1080p',
 '720p': '720p',
 'Välj basmapp för webbbilder': 'Choose a base folder for web images',
 'Välj bildmapp': 'Choose image folder',
 'Välj AVIF/HEIC-bilder': 'Choose AVIF/HEIC images',
 'AVIF/HEIC (*.avif *.heic *.heif)': 'AVIF/HEIC (*.avif *.heic *.heif)',
 'Välj JPEG-mapp': 'Choose JPEG folder',
 'Öppna foto': 'Open photo',
 'Bilder (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp)': 'Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff '
                                                          '*.bmp)',
 'Spara redigerad kopia': 'Save edited copy',
 'PNG (*.png);;JPEG (*.jpg);;WEBP (*.webp)': 'PNG (*.png);;JPEG (*.jpg);;WEBP (*.webp)',
 'Välj källmapp': 'Choose source folder',
 'Välj arkivmapp': 'Choose archive folder',
 'Spara logg': 'Save log',
 'Text (*.txt)': 'Text (*.txt)',
 'Ohanterat fel': 'Unhandled error',
 'Ogiltig mapp': 'Invalid folder',
 'Välj en giltig videomapp och en separat målmapp utanför källmappen.': 'Choose a valid video folder and a '
                                                                        'separate destination outside the '
                                                                        'source folder.',
 'Välj en giltig bildmapp och en separat målmapp utanför källmappen.': 'Choose a valid image folder and a '
                                                                       'separate destination outside the '
                                                                       'source folder.',
 'Välj en giltig musikmapp och en separat utmatningsmapp utanför källmappen.': 'Choose a valid music folder '
                                                                               'and a separate output folder '
                                                                               'outside the source folder.',
 'Ogiltig länk': 'Invalid link',
 'Sparat': 'Saved',
 'Kunde inte spara': 'Could not save',
 'Saknade tillägg': 'Missing packages',
 'Vill du installera saknade frivilliga Python-tillägg?\\n': 'Install missing optional Python packages?\\n',
 'Ingenting installeras utan ditt godkännande.': 'Nothing is installed without your approval.',
 'Python-tillägg': 'Python packages',
 'Installera/uppdatera Pillow, pillow-heif och piexif?\\nDetta använder samma Python-miljö som appen.\\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': 'Install/update '
                                                                                                                                                                                         'Pillow, '
                                                                                                                                                                                         'pillow-heif '
                                                                                                                                                                                         'and '
                                                                                                                                                                                         'piexif?\\nThis '
                                                                                                                                                                                         'uses '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'same '
                                                                                                                                                                                         'Python '
                                                                                                                                                                                         'environment '
                                                                                                                                                                                         'as '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app.\\nPyQt6 '
                                                                                                                                                                                         'cannot '
                                                                                                                                                                                         'be '
                                                                                                                                                                                         'safely '
                                                                                                                                                                                         'updated '
                                                                                                                                                                                         'while '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app '
                                                                                                                                                                                         'is '
                                                                                                                                                                                         'running; '
                                                                                                                                                                                         'update '
                                                                                                                                                                                         'it '
                                                                                                                                                                                         'after '
                                                                                                                                                                                         'closing '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app.',
 'Välj länkar': 'Choose links',
 'Ange bildlänkar och en basmapp.': 'Enter image links and a base folder.',
 'Fel länkar': 'Invalid links',
 'Använd direkta HTTPS-bildlänkar här. Blocket-annonser hör hemma i Blocket-fliken.': 'Use direct HTTPS '
                                                                                      'image links here. '
                                                                                      'Blocket ads belong in '
                                                                                      'the Blocket tab.',
 'Ange länkar': 'Enter links',
 'Ange minst en annonslänk.': 'Enter at least one ad link.',
 'Använd Blocket-annonslänkar här. Direkta bilder hör hemma i Webbbilder-fliken.': 'Use Blocket ad links '
                                                                                   'here. Direct image links '
                                                                                   'belong in the Web Images '
                                                                                   'tab.',
 'Kunde inte öppna mappen': 'Could not open folder',
 'Välj bilder': 'Choose images',
 'Välj bilder och målmapp först.': 'Choose images and a destination folder first.',
 'Klipp': 'Crop',
 'Dra en tydlig markering på bilden först.': 'Draw a clear selection on the image first.',
 'Välj foto': 'Choose photo',
 'Öppna ett foto först.': 'Open a photo first.',
 'Original': 'Original',
 'Välj ett annat filnamn så originalet inte skrivs över.': 'Choose a different filename so the original is '
                                                           'not overwritten.',
 'Klart': 'Done',
 'Sparad:': 'Saved:',
 'Fel': 'Error',
 'Skriv över?': 'Overwrite?',
 'Välj en giltig källmapp och arkivmapp.': 'Choose a valid source folder and archive folder.',
 'Inga filer': 'No files',
 'Inga bilder eller videor hittades.': 'No images or videos were found.',
 'Arkivmappen måste skilja sig från källmappen.': 'The archive folder must be different from the source '
                                                  'folder.',
 'Loggfel': 'Log error',
 'Autostart kunde inte ändras': 'Could not change startup setting',
 'Installationsfel': 'Installation error',
 'Installation': 'Installation',
 'Klart. Starta om appen för att aktivera tilläggen.': 'Done. Restart the app to activate the packages.',
 'Installationen misslyckades.': 'Installation failed.',
 'Installera saknade frivilliga Python-tillägg?': 'Install missing optional Python packages?',
 'Vill du installera/uppdatera Pillow, pillow-heif och piexif?': 'Install/update Pillow, pillow-heif and '
                                                                 'piexif?',
 '\nDetta använder samma Python-miljö som appen.\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': '\n'
                                                                                                                                   'This '
                                                                                                                                   'uses '
                                                                                                                                   'the '
                                                                                                                                   'same '
                                                                                                                                   'Python '
                                                                                                                                   'environment '
                                                                                                                                   'as '
                                                                                                                                   'the '
                                                                                                                                   'app.\n'
                                                                                                                                   'PyQt6 '
                                                                                                                                   'cannot '
                                                                                                                                   'be '
                                                                                                                                   'safely '
                                                                                                                                   'updated '
                                                                                                                                   'while '
                                                                                                                                   'the '
                                                                                                                                   'app '
                                                                                                                                   'is '
                                                                                                                                   'running; '
                                                                                                                                   'update '
                                                                                                                                   'it '
                                                                                                                                   'after '
                                                                                                                                   'closing '
                                                                                                                                   'the '
                                                                                                                                   'app.',
 'Skriv över': 'Overwrite',
 ' dagar': ' days',
 ' timmar': ' hours',
 ' minuter': ' minutes',
 ' sekunder': ' seconds',
 'Installera/uppdatera Pillow, pillow-heif och piexif?\nDetta använder samma Python-miljö som appen.\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': 'Install/update '
                                                                                                                                                                                       'Pillow, '
                                                                                                                                                                                       'pillow-heif '
                                                                                                                                                                                       'and '
                                                                                                                                                                                       'piexif?\n'
                                                                                                                                                                                       'This '
                                                                                                                                                                                       'uses '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'same '
                                                                                                                                                                                       'Python '
                                                                                                                                                                                       'environment '
                                                                                                                                                                                       'as '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app.\n'
                                                                                                                                                                                       'PyQt6 '
                                                                                                                                                                                       'cannot '
                                                                                                                                                                                       'be '
                                                                                                                                                                                       'safely '
                                                                                                                                                                                       'updated '
                                                                                                                                                                                       'while '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app '
                                                                                                                                                                                       'is '
                                                                                                                                                                                       'running; '
                                                                                                                                                                                       'update '
                                                                                                                                                                                       'it '
                                                                                                                                                                                       'after '
                                                                                                                                                                                       'closing '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app.',
 'Autostart is supported on Windows, macOS and Linux only.': 'Autostart stöds bara på Windows, macOS och '
                                                             'Linux.',
 'Output folder restricted': 'Output folder restricted',
 'Utdata måste sparas under MediaForge-appens mapp.': 'All generated files must be saved inside the '
                                                      'MediaForge application folder.'}


UI_TRANSLATIONS.update({
    'Dubblettfinnare': 'Duplicate finder',
    'Ljud från video': 'Audio from video',
    'Hitta identiska filer med SHA-256 och visuellt liknande bilder med perceptuell hash. Inga filer ändras under skanningen.': 'Find identical files with SHA-256 and visually similar images with perceptual hashes. No files are changed during scanning.',
    'Välj mapp att skanna…': 'Choose a folder to scan…',
    'Skanna mapp': 'Folder to scan',
    'Välj skanningsmapp': 'Choose scan folder',
    'Likhetströskel (0–20; lägre = striktare)': 'Similarity threshold (0–20; lower is stricter)',
    'Välj minst en fil att behålla i varje grupp. Omarkerade kopior flyttas till appens karantänmapp; inget raderas permanent.': 'Choose at least one file to keep in each group. Unchecked copies are moved to the app quarantine; nothing is permanently deleted.',
 '🔍 Skanna efter dubbletter': '🔍 Scan for duplicates',
 'Skanna datorn efter bild-/videodubbletter…': 'Scan the computer for image/video duplicates…',
 'INFO: Letar efter bild- och videofiler i de valda diskarna…': 'INFO: Searching selected drives for image and video files…',
 'Skanna alla tillgängliga diskar efter bild- och videofiler? Stora diskar kan ta lång tid. Skanningen läser filer men ändrar ingenting.': 'Scan all available drives for image and video files? Large drives may take a long time. Scanning reads files but changes nothing.',
 'Hittade inga tillgängliga diskar att skanna.': 'No available drives were found to scan.',
 'Tillgängliga rötter: {roots}': 'Available roots: {roots}',
 'Avbryt skanning': 'Cancel scan',
    'Flytta omarkerade till karantän…': 'Move unchecked files to quarantine…',
    'Avbryt flytt': 'Cancel move',
    'Skannar filer…': 'Scanning files…',
    'Skanningen avbröts.': 'Scan cancelled.',
    'Hittade {groups} grupper med {files} filer.': 'Found {groups} groups with {files} files.',
    'Inga dubbletter hittades.': 'No duplicates found.',
    'Välj filer att behålla': 'Choose files to keep',
    'Markera minst en fil att behålla i varje dubblettgrupp.': 'Select at least one file to keep in every duplicate group.',
    'Inga filer valda': 'No files selected',
    'Avmarkera kopior som ska flyttas till karantän först.': 'Uncheck copies to move to quarantine first.',
    'Flytta {count} omarkerade filer till karantän under MediaForge_Data/Output/Duplicates? Filerna kan återställas manuellt därifrån.': 'Move {count} unchecked files to quarantine under MediaForge_Data/Output/Duplicates? You can restore them manually from there.',
    'Bekräfta karantänflytt': 'Confirm quarantine move',
    'Flytt till karantän klar: {moved} flyttade, {failed} fel.': 'Quarantine move finished: {moved} moved, {failed} errors.',
    'Identiska filer': 'Exact duplicate files',
    'Visuellt liknande bilder': 'Visually similar images',
    'Grupp': 'Group',
    'Behåll': 'Keep',
    'Fil': 'File',
    'Matchning': 'Match type',
    'Välj mapp med videor…': 'Choose a video folder…',
    'Spara nya filer i': 'Save new files to',
    'Ljudformat': 'Audio format',
    'Extrahera ljud från videor': 'Extract audio from videos',
    'Ta bort ljudspår och spara videokopia': 'Remove audio and save a video copy',
    'Extrahera ljud till MP3, WAV eller FLAC, eller skapa en videokopia där ljudspåren tas bort. Originalfilerna lämnas orörda.': 'Extract audio to MP3, WAV, or FLAC, or create a video copy with its audio tracks removed. Original files are left untouched.',
    'Ljudextrahering konverterar ljudspåret till valt format. Borttagning kopierar videospåret utan omkodning och utan ljudspår. Kräver FFmpeg.': 'Audio extraction converts the audio track to the selected format. Removing audio copies the video stream without re-encoding or audio. Requires FFmpeg.',
    'Välj en giltig videomapp och en målmapp som inte innehåller källmappen och inte ligger inuti den.': 'Choose a valid video folder and a destination that neither contains nor is inside the source folder.',
    'Välj en giltig videomapp.': 'Choose a valid video folder.',
    'Välj en giltig mapp att skanna.': 'Choose a valid folder to scan.',
    'Extraherar ljud från': 'Extracting audio from',
    'Tar bort ljudspår från': 'Removing audio from',
    'Skanningen avbröts.': 'The scan was cancelled.',
    'Färgprofiler': 'Color profiles',
    'Konvertera bilder mellan sRGB, Display P3 och Adobe RGB (1998). Inbäddade profiler används automatiskt; för omärkta bilder väljer du antagen källprofil.': 'Convert images between sRGB, Display P3, and Adobe RGB (1998). Embedded profiles are used automatically; choose an assumed source profile for untagged images.',
    'Antagen profil för bilder utan inbäddad profil': 'Assumed profile for images without an embedded profile',
    'Konvertera till': 'Convert to',
    'Bilder sparas i samma filformat. Qt måste ha stöd för bildformatet. Konvertering kan ändra pixelvärden och metadata kanske inte följer med; originalfilerna behålls.': 'Images are saved in the same file format. Qt must support that image format. Pixel values may change and metadata might not be retained; originals are preserved.',
    '🎨 Konvertera färgprofiler': '🎨 Convert color profiles',
    'Välj en giltig bildmapp.': 'Choose a valid image folder.',
    'Välj en giltig bildmapp och en målmapp som är skild från källmappen.': 'Choose a valid image folder and a destination separate from the source folder.',
    'Videostabilisering': 'Video stabilization',
    'Stabilisera skakiga videor med FFmpeg deshake och spara H.264-kopior. Omkodning kan påverka kvalitet och tar tid; originalen ändras inte.': 'Stabilize shaky videos with FFmpeg deshake and save H.264 copies. Re-encoding takes time and may affect quality; originals are unchanged.',
    'Styrka': 'Strength',
    'Mild': 'Mild',
    'Normal': 'Normal',
    'Stark': 'Strong',
    '🎥 Stabilisera videomapp': '🎥 Stabilize video folder',
    'Ljudförbättring': 'Audio enhancement',
    'Normalisera ljudstyrka med EBU-loudness-normalisering eller minska konstant bakgrundsbrus. Ljud bearbetas med FFmpeg; videospåret kopieras utan omkodning.': 'Normalize loudness with EBU loudness normalization or reduce steady background noise. Audio is processed with FFmpeg; video streams are copied without re-encoding.',
    'Välj mapp med ljud eller video…': 'Choose an audio or video folder…',
    'Spara bearbetade kopior i': 'Save processed copies to',
    'Brusreducering kan påverka ljudkvaliteten. Resultat sparas som nya filer; originalen lämnas orörda.': 'Noise reduction can affect audio quality. Results are saved as new files; originals are left untouched.',
    '🔊 Normalisera ljudvolym': '🔊 Normalize audio loudness',
    'Minska bakgrundsbrus': 'Reduce background noise',
    'Välj en giltig ljud- eller videomapp.': 'Choose a valid audio or video folder.',
    'Välj en giltig källmapp och en separat målmapp.': 'Choose a valid source folder and a separate destination folder.',
    'Codec-rapport': 'Codec report',
    'Läs teknisk information om ljud- och videofiler med ffprobe (installeras tillsammans med FFmpeg).': 'Inspect technical details of audio and video files using ffprobe (installed with FFmpeg).',
    'Välj mapp med mediafiler…': 'Choose a folder with media files…',
    '📊 Skapa codec-rapport': '📊 Create codec report',
    'Exportera CSV…': 'Export CSV…',
    'Exportera codec-rapport': 'Export codec report',
    'Export klar': 'Export complete',
    'CSV sparad:': 'CSV saved:',
    'Exportfel': 'Export error',
    'Container': 'Container',
    'Längd': 'Duration',
    'Video-codec': 'Video codec',
    'Upplösning': 'Resolution',
    'Bildfrekvens': 'Frame rate',
    'Video-bitrate': 'Video bitrate',
    'Ljud-codec': 'Audio codec',
    'Ljudformat': 'Audio format',
    'Ljud-bitrate': 'Audio bitrate',
    'Fel': 'Error',
    'Videostabilisering avbruten.': 'Video stabilization cancelled.',
    'Ljudbearbetning avbruten.': 'Audio processing cancelled.',
    'Färgprofilkonvertering avbruten.': 'Color profile conversion cancelled.',
    'Inga stödda bilder hittades.': 'No supported images found.',
    'Inga ljud- eller videofiler hittades.': 'No audio or video files were found.',
    'Codec-rapport avbruten.': 'Codec report cancelled.',
    'Videostabilisering avbruten': 'Video stabilization cancelled',
    'Ljudbearbetning': 'Audio processing',
    'Codec-rapport klar.': 'Codec report complete.',
    'Stabiliserad kopia:': 'Stabilized copy:',
    'Normaliserad:': 'Normalized:',
    'Brusreducerad:': 'Noise reduced:',
})

UI_TRANSLATIONS.update({
    'Bildbibliotek': 'Photo library',
    'Öppna en bildmapp och bläddra bland originalen. Redigering och komprimering skapar kopior; flytt till papperskorgen kräver bekräftelse.': 'Browse a folder of originals. Editing and compression create copies; moving an image to trash requires confirmation.',
    'Bildmapp': 'Image folder',
    '📂 Öppna bildmapp…': '📂 Open image folder…',
    '🔄 Uppdatera lista': '🔄 Refresh list',
    'Inkludera undermappar': 'Include subfolders',
    'Föregående': 'Previous',
    'Nästa': 'Next',
    'Helskärm': 'Full screen',
    'Skriv ut…': 'Print…',
    'Välj en bildmapp att bläddra i.': 'Choose an image folder to browse.',
    'Skannar bildmappen…': 'Scanning image folder…',
    'Inga bilder hittades.': 'No images found.',
    'Bilder hittade: {count}': 'Images found: {count}',
    'Välj en bild från listan.': 'Select an image from the list.',
    'Bild {current} av {total} · {name} · {width} × {height}': 'Image {current} of {total} · {name} · {width} × {height}',
    'Bild {current} av {total} · {name} · ←/→ · Esc': 'Image {current} of {total} · {name} · ←/→ · Esc',
    'Kunde inte läsa mappen:': 'Could not read folder:',
    'Kunde inte visa bilden:': 'Could not display image:',
    'Välj en bild först.': 'Select an image first.',
    'Välj en bild': 'Choose an image',
    'Kunde inte starta vald skrivare.': 'Could not start the selected printer.',
    'Utskrift avbruten.': 'Printing cancelled.',
    'Kunde inte skriva ut bilden:': 'Could not print image:',
    'Skickat till skrivaren: {name}': 'Sent to printer: {name}',
    'Välj en giltig bildmapp.': 'Choose a valid image folder.',
    'Bildformat som stöds: JPEG, PNG, WEBP, TIFF, BMP, GIF, SVG samt HEIC/HEIF/AVIF med pillow-heif.': 'Supported formats: JPEG, PNG, WEBP, TIFF, BMP, GIF, SVG, and HEIC/HEIF/AVIF with pillow-heif.',
})

UI_TRANSLATIONS.update({
    'Jämför vald grupp…': 'Compare selected group…',
    'Jämför dubbletter': 'Compare duplicates',
    'Dubblettgrupp {group} · {count} filer': 'Duplicate group {group} · {count} files',
    'Jämför filerna; bildgrupper visas sida vid sida. Markera vilka filer du vill behålla. Omarkerade flyttas till karantän först efter separat bekräftelse.': 'Compare files; image groups are shown side by side. Mark which files to keep. Unchecked files are moved to quarantine only after a separate confirmation.',
    'Behåll den här filen': 'Keep this file',
    'Behåll bara denna': 'Keep only this one',
    'Behåll alla i gruppen': 'Keep all in this group',
    'Klar': 'Done',
    'Ingen bildförhandsvisning för den här filtypen.': 'No image preview is available for this file type.',
    'Förhandsvisning kunde inte läsas:': 'Could not load preview:',
    '{size} byte · ändrad {date}': '{size} bytes · modified {date}',
    '{width} × {height} · {size} byte · ändrad {date}': '{width} × {height} · {size} bytes · modified {date}',
})

UI_TRANSLATIONS.update({
    'Bildspel → MP4': 'Slideshow → MP4',
    'Välj bilder, dra dem till önskad ordning och skapa ett MP4-bildspel med valfri övergång och musik. Bilder beskärs inte; olika bildformat får svarta kanter.': 'Select images, drag them into the desired order, and create an MP4 slideshow with an optional transition and music. Images are not cropped; different aspect ratios get black bars.',
    'Valda bilder (dra för att ändra ordning)': 'Selected images (drag to reorder)',
    'Välj bilder…': 'Choose images…',
    'Ta bort valda': 'Remove selected',
    'Rensa lista': 'Clear list',
    'Bildlängd (sekunder)': 'Duration per image (seconds)',
    'Övergång': 'Transition',
    'Ingen övergång': 'None',
    'Tona': 'Fade',
    'Svep vänster': 'Wipe left',
    'Skjut vänster': 'Slide left',
    'Övergångstid (sekunder)': 'Transition duration (seconds)',
    'Videostorlek': 'Video size',
    'Full HD · 1920 × 1080': 'Full HD · 1920 × 1080',
    'HD · 1280 × 720': 'HD · 1280 × 720',
    'Kvadrat · 1080 × 1080': 'Square · 1080 × 1080',
    'Musik (valfritt)': 'Music (optional)',
    'Välj en ljudfil…': 'Choose an audio file…',
    'Välj musik…': 'Choose music…',
    'Utdatafil (MP4)': 'Output file (MP4)',
    '💾 Spara som…': '💾 Save as…',
    'Spara bildspel': 'Save slideshow',
    'Kräver FFmpeg. HEIC/HEIF/AVIF kräver pillow-heif. Musik loopas vid behov och kapas till videons längd. Exporten kodas som H.264/AAC; originalbilder och musik ändras inte.': 'Requires FFmpeg. HEIC/HEIF/AVIF need pillow-heif. Music loops if needed and is trimmed to the video duration. The export uses H.264/AAC; original images and music are unchanged.',
    '🎞️ Skapa bildspel': '🎞️ Create slideshow',
    'Inga bilder valda': 'No images selected',
    'Välj minst en bild till bildspelet.': 'Choose at least one image for the slideshow.',
    'Ogiltig bildfil': 'Invalid image file',
    'En eller flera valda bildfiler kan inte hittas.': 'One or more selected image files could not be found.',
    'Ogiltig utdatafil': 'Invalid output file',
    'Välj ett filnamn som slutar på .mp4.': 'Choose a filename ending in .mp4.',
    'Ogiltig musikfil': 'Invalid music file',
    'Välj en giltig ljudfil eller rensa musikfältet.': 'Choose a valid audio file or clear the music field.',
    'Bekräfta ersättning': 'Confirm replacement',
    'Filen finns redan. Vill du ersätta den när det nya bildspelet är klart?': 'The file already exists. Replace it when the new slideshow is complete?',
    'Bilderna är klara; FFmpeg skapar MP4-filen…': 'Images are ready; FFmpeg is creating the MP4…',
    'Bildspel avbrutet.': 'Slideshow cancelled.',
    'MediaForge-startaren saknas. Autostart använder inte .pyw-filen eftersom den kan visa Python-ikonen.': 'The MediaForge launcher is missing. Autostart will not use the .pyw file because it may show a Python icon.',
    'MediaForge-startaren start_mediaforge.sh saknas. Autostart använder inte .pyw-filen.': 'The MediaForge start_mediaforge.sh launcher is missing. Autostart will not use the .pyw file.',
    'Loggfil:': 'Log file:',
    'Fellogg:': 'Error log:',
    'Öppna fellogg': 'Open error log',
    'Felloggen kunde inte öppnas:': 'Could not open the error log:',
    'Öppna MediaForge': 'Open MediaForge',
    'Avsluta MediaForge': 'Quit MediaForge',
    'Resultatläge': 'Output mode',
    'Spara bearbetade kopior i arkivmappen': 'Save processed copies in archive folder',
    'Spara ny _rensad-kopia i källmappen': 'Save a new _rensad copy in source folder',
    'Skriv över originalfiler i källmappen': 'Overwrite original files in source folder',
    'Ersätt tidigare _rensad-kopior': 'Replace existing _cleaned copies',
    'Filer och resultat (nya kopior i källmappen)': 'Files and output (new copies in source folder)',
    'Filer och resultat (originalen skrivs över)': 'Files and output (originals will be overwritten)',
    'Välj full metadatarensning innan du sparar i källmappen.': 'Select full metadata removal before saving in the source folder.',
    'Skriv över originalfilerna? Detta kan inte ångras. MediaForge skapar en tillfällig kopia och ersätter varje original först när rensningen lyckats.': 'Overwrite the original files? This cannot be undone. MediaForge creates a temporary copy and replaces each original only after cleanup succeeds.',
    'Bekräfta överskrivning': 'Confirm overwrite',
    'Originalfiler skrivs över': 'Original files will be overwritten',
    'Rensa metadata och skriv över…': 'Remove metadata and overwrite…',
    'Originalen ersätts efter lyckad rensning. Misslyckade filer lämnas orörda.': 'Originals are replaced after successful cleanup. Files that fail are left unchanged.',
    'Bildförbättring används bara när resultatet sparas i arkivmappen.': 'Image enhancement is only used when saving to the archive folder.',
    'Originalen lämnas orörda; resultat sparas i den valda arkivmappen.': 'Originals remain untouched; results are saved in the selected archive folder.',
    'Nya rensade kopior får suffixet _rensad och sparas bredvid källfilerna.': 'New cleaned copies get the _rensad suffix and are saved beside the source files.',
    'Original ersätts först när en tillfällig kopia har rensats klart.': 'Originals are replaced only after a temporary copy has been cleaned successfully.',
    'Fil': 'File',
    'Visa': 'View',
    'Hjälp': 'Help',
    'Avsluta': 'Quit',
    'Anpassa flikar': 'Customize tabs',
    'Textstorlek': 'Text size',
    'Mindre': 'Smaller',
    'Standard': 'Default',
    'Större': 'Larger',
    'Extra stor': 'Extra large',
    'Mörkt tema': 'Dark theme',
    'Enkelt läge – vanliga verktyg': 'Simple mode – common tools',
    'Stäng/minimera till systemfältet': 'Close/minimize to system tray',
    'Minimera till systemfältet': 'Minimize to system tray',
    'Avsluta MediaForge': 'Quit MediaForge',
    'Öppna MediaForge': 'Open MediaForge',
    'Hjälp och support': 'Help & support',
    'Support för MediaForge': 'MediaForge support',
    'Snabbhjälp': 'Quick help',
    'Kom igång': 'Getting started',
    'Krav och verktyg': 'Requirements and tools',
    'Loggar och integritet': 'Logs and privacy',
    'Kopiera diagnostik för support': 'Copy diagnostics for support',
    'GitHub-sidan kunde inte öppnas.': 'Could not open the GitHub page.',
    'MediaForge behöver systemets Python 3.10 eller senare. Appen installerar inte en egen Python-runtime.': 'MediaForge needs system Python 3.10 or later. The app does not install its own Python runtime.',
    'Video, bildspel och ljudverktyg behöver FFmpeg. Bred metadatahantering fungerar bäst med ExifTool.': 'Video, slideshow, and audio tools require FFmpeg. ExifTool is recommended for broad metadata support.',
    'Fellogg finns under Logs/errors.log. Läs igenom loggarna innan du delar dem; de kan innehålla filvägar och annons-ID:n.': 'The error log is under Logs/errors.log. Review logs before sharing; they may contain file paths and ad IDs.',
    'Diagnostik innehåller bara versions- och miljöinformation, inte dina filer eller logginnehåll.': 'Diagnostics contain only version and environment information, not your files or log contents.',
    'Kopiera diagnostik': 'Copy diagnostics',
    'Öppna GitHub-support': 'Open GitHub support',
    'Stäng': 'Close',
    'Diagnostik kopierad till urklipp.': 'Diagnostics copied to clipboard.',
    'Visa alla flikar': 'Show all tabs',
    'Fliken visas inte i valt arbetsläge.': 'This tab is outside the selected workspace mode.',
    'Inga flikar visas. Öppna menyn Flikar och markera de flikar du vill använda.': 'No tabs are shown. Open the Tabs menu and check the tabs you want to use.',
    'Dölj alla flikar': 'Hide all tabs',
    'Markera för att visa fliken; avmarkera för att dölja den.': 'Check to show this tab; uncheck to hide it.',
    'Appversion': 'App version',
    'Operativsystem': 'Operating system',
    'Python': 'Python',
    'Qt': 'Qt',
    'FFmpeg': 'FFmpeg',
    'ExifTool': 'ExifTool',
    'Tillgänglig': 'Available',
    'Saknas': 'Missing',
    'Minst en flik måste vara synlig i valt arbetsläge.': 'At least one tab must stay visible in the selected mode.'
})

UI_TRANSLATIONS.update({
    'Beskär/redigera…': 'Crop/edit…',
    'Skärpa upp…': 'Sharpen…',
    'Minska filstorlek…': 'Reduce file size…',
    'Flytta till papperskorgen…': 'Move to trash…',
    'Bevara EXIF i komprimerad kopia (kan innehålla platsdata)': 'Keep EXIF in compressed copy (may contain location data)',
    'Skärpegrad (högre = skarpare)': 'Sharpening strength (higher = sharper)',
    'Välj format för en komprimerad kopia': 'Choose format for compressed copy',
    'WebP (behåll transparens)': 'WebP (preserve transparency)',
    'JPEG (vit bakgrund)': 'JPEG (white background)',
    'Kvalitet (lägre = mindre fil)': 'Quality (lower = smaller file)',
    'Skriva över {path}?': 'Overwrite {path}?',
    'Spara som ny kopia': 'Save as a new copy',
    'Skriv över originalet': 'Overwrite the original',
    'Välj hur bilden ska sparas': 'Choose how to save the image',
    'Överskrivning stöds inte för detta format; spara som en kopia.': 'Overwriting is not supported for this format; save as a copy.',
    'Bekräfta överskrivning': 'Confirm overwrite',
    'Skriva över {name}? Detta kan inte ångras.': 'Overwrite {name}? This cannot be undone.',
    'Originalen har skrivits över: {path}': 'Original replaced: {path}',
    'Originalet har skrivits över: {path}': 'Original overwritten: {path}',
    'Ingen originalfil är vald.': 'No source image is selected.',
    'Originalet har inte ändrats och ingen kopia blev mindre.': 'The original was not changed, and no smaller copy was produced.',
    'Originalet ändrades under bearbetningen; ingen överskrivning gjordes.': 'The original changed during processing; it was not overwritten.',
    'Den komprimerade bilden blev inte mindre; originalet lämnades orört.': 'The compressed image was not smaller; the original was left unchanged.',
    'Komprimerad kopia sparad: {path} ({percent:.1f}% mindre)': 'Compressed copy saved: {path} ({percent:.1f}% smaller)',
    'PNG optimeras förlustfritt; filen blir inte alltid mindre.': 'PNG is optimized losslessly; the file may not always get smaller.',
    'Kopia sparad: {path}': 'Copy saved: {path}',
    'Källfilen flyttades till papperskorgen. Den mindre versionen finns här: {path}': 'The source was moved to the trash. The smaller version is here: {path}',
    'Kopian blev {percent:.1f}% mindre ({before} → {after}).': 'The copy is {percent:.1f}% smaller ({before} → {after}).',
    'Ingen storleksminskning': 'No size reduction',
    'Den komprimerade kopian blev inte mindre än originalet. Originalet har inte ändrats; kopian finns i {path}.': 'The compressed copy is not smaller than the original. The original is unchanged; the copy is at {path}.',
    'Ersätta originalet?': 'Replace the original?',
    'Kopian är mindre. Vill du använda den i bildmappen och flytta originalet till systempapperskorgen? Originalet kan återställas därifrån; diskutrymmet frigörs först när papperskorgen töms.': 'The copy is smaller. Use it in the image folder and move the original to the system trash? The original can be restored from there; disk space is freed only after the trash is emptied.',
    'Källfilen ändrades': 'Source file changed',
    'Källfilen ändrades under komprimeringen. Originalet har inte ersatts; den nya kopian finns i {path}.': 'The source file changed during compression. The original was not replaced; the new copy is at {path}.',
    'Källfilen ändrades; den har inte flyttats till papperskorgen.': 'The source file changed; it was not moved to the trash.',
    'Flytta till papperskorgen?': 'Move to trash?',
    'Flytta {name} till systempapperskorgen? Originalet kan återställas därifrån.': 'Move {name} to the system trash? The original can be restored from there.',
    'Bild flyttad till papperskorgen: {name}': 'Image moved to trash: {name}',
    'Kunde inte flytta bilden': 'Could not move image',
    'Den här skrivbordsmiljön har inget tillgängligt systemfält.': 'This desktop environment has no available system tray.',
    'Kunde inte förbereda SVG-bilden för redigering.': 'Could not prepare the SVG image for editing.',
    'Kunde inte omvandla SVG-bilden till PNG.': 'Could not convert the SVG image to PNG.',
    'Animerad bild': 'Animated image',
    'Den här åtgärden skapar en stillbild från den första bildrutan. Vill du fortsätta?': 'This action creates a still image from the first frame. Continue?',
    'Källfilen har flyttats eller ändrats; ingen ersättning gjordes.': 'The source file was moved or changed; no replacement was made.',
    'Källfilen ändrades; den har inte flyttats till papperskorgen.': 'The source file changed; it was not moved to the trash.'
})

UI_TRANSLATIONS.update({
 'Kontrollera att källfilen fortfarande finns och går att läsa; kör sedan om skanningen eller jobbet.': 'Check that the source file still exists and is readable, then rescan or rerun the job.',
 'Kontrollera att FFmpeg/ffprobe finns installerat och är tillgängligt via PATH, eller välj dess mapp under Verktyg → Externa verktyg…': 'Check that FFmpeg/ffprobe is installed and available on PATH, or choose its folder under Tools → External tools…',
 'Kontrollera att filen inte är skadad och att formatet stöds; prova en annan fil eller uppdatera FFmpeg via systemets vanliga metod.': 'Check that the file is not damaged and that its format is supported; try another file or update FFmpeg using your usual system method.',
 'Kontrollera internetanslutningen och försök igen; servern kan också begränsa eller tillfälligt neka hämtningen.': 'Check the internet connection and retry; the server may also be limiting or temporarily rejecting the download.',
 'Kontrollera att källfilens format stöds och att nödvändigt stöd för HEIC/HEIF/AVIF är tillgängligt.': 'Check that the source format is supported and that HEIC/HEIF/AVIF support is available when needed.',
 'Välj en annan målfil eller målmapp, eller slå på ersättning om du avsiktligt vill skriva över en befintlig kopia.': 'Choose another output file or folder, or enable replacement if you intentionally want to overwrite an existing copy.',
 'Använd Verktyg → Kontrollera/installera Python-tillägg… och kontrollera felloggen om paketet fortfarande saknas.': 'Use Tools → Check/install Python packages… and review the error log if the package is still missing.',
 'Kontrollera källfilen och målmappen. Detaljer finns i Logs/errors.log om felet kvarstår.': 'Check the source file and destination folder. Details are in Logs/errors.log if the error persists.',

 'Bildförbättring': 'Photo enhancement',
 'Datum & EXIF': 'Date & EXIF',
 'Bildoptimering': 'Image optimization',
 'Videokonvertering': 'Video conversion',
 '💿 Skapa musik-DVD': '💿 Create music DVD',
 'Aktivitetslogg': 'Activity log',
 'Webbbilder → JPEG': 'Web images → JPEG',
 'Blocket → JPEG': 'Blocket → JPEG',
 'AVIF/HEIC → JPEG': 'AVIF/HEIC → JPEG',
 'Fotoredigerare': 'Photo editor',
 'Öppna ett foto. Dra över förhandsvisningen för att markera ett område att beskära, korrigera röda ögon eller sudda ut.': 'Open a photo. Drag over the preview to select an area to crop, correct red-eye, or blur.',
 'Positiva värden roterar moturs; negativa värden roterar medurs.': 'Positive values rotate counter-clockwise; negative values rotate clockwise.',

 'Räta upp (grader)': 'Straighten (degrees)',
 'Räta upp': 'Straighten',
 'Ta bort röda ögon i markering': 'Remove red-eye in selection',
 'Gör markering suddig (valfritt)': 'Blur selection (optional)',
 'Välj ett område i bilden först.': 'Select an area in the image first.',
 'Markera ett litet område runt de röda ögonen.': 'Select a small area around the red eyes.',
 'Markera området som ska suddas ut.': 'Select the area to blur.',
 'Röda ögon korrigerade:': 'Red-eye corrected:',
 'Område suddat ut:': 'Area blurred:',
 'Horisonten justerad {angle}°:': 'Horizon adjusted by {angle}°:',
 'Sök i hjälpen…': 'Search help…',
 'Ingen hjälptext matchar sökningen.': 'No help text matches your search.',
        'Guide steg {current} av {total}': 'Guide step {current} of {total}',
        'Guiden visar hur du hittar ett verktyg, väljer material och följer ett jobb. Den startar inget jobb och ändrar inga filer.': 'This guide shows how to find a tool, choose media, and follow a job. It does not start a job or change files.',
        'Interaktiv guide…': 'Interactive guide…',
 'Välkommen till MediaForge': 'Welcome to MediaForge',
 'Välj arbetsläge och verktyg': 'Choose a mode and tool',
 'Välj indata och utdata': 'Choose input and output',
 'Granska inställningar och starta': 'Review settings and start',
 'Följ resultatet och kontrollera loggen': 'Follow progress and review the log',
 'Stäng guiden': 'Finish guide',
 'Öppna valt verktyg': 'Open selected tool',
 'Välj Foto, Video eller Alla högst upp. Flikar kan visas och döljas från Visa → Flikar.': 'Choose Photo, Video, or All at the top. Show or hide tabs from View → Tabs.',
 'Välj en lämplig flik. Bildbibliotek och fotoredigerare öppnar källor utan att ändra dem. Bearbetningsverktyg skapar resultatkopior om inte ett särskilt läge säger annat.': 'Choose a suitable tab. The photo library and editor open sources without changing them. Processing tools create output copies unless a specific mode says otherwise.',
 'Välj en fil eller mapp och granska målplatsen. Kontrollera att det finns tillräckligt med utrymme innan ett stort jobb.': 'Choose a file or folder and review the destination. Check available space before a large job.',
 'Kontrollera format, kvalitet och metadataalternativ. Kör ett litet jobb först om du är osäker på resultatet.': 'Check format, quality, and metadata options. Try a small job first if you are unsure about the result.',
 'Följ förloppet och läs aktivitetsloggen. Fel visar ofta ett förslag på nästa steg; avbrutna original ska förbli orörda.': 'Follow progress and read the activity log. Errors often include a suggested next step; source originals should remain untouched.',
 'Kontrollera/installera Python-tillägg…': 'Check/install Python packages…',
 'Visa MediaForge i Utforskaren (högerklicksmeny)': 'Add MediaForge to File Explorer (right-click menu)',
 'Registrera MediaForge som bildvisare': 'Register MediaForge as an image viewer',
 'Standardprogram ändras inte. Välj MediaForge manuellt i operativsystemets inställningar.': 'The default app is not changed. Choose MediaForge manually in your operating system settings.',
 'Håll datorn vaken under jobb': 'Keep the computer awake during jobs',
 'Bevaka källmappen och fråga innan nya filer behandlas': 'Watch the source folder and ask before processing new files',
 'MediaForge bevakar källmappen. Nya filer bearbetas aldrig utan bekräftelse.': 'MediaForge is watching the source folder. New files are never processed without confirmation.',
 'Hittade {count} nya mediefiler i den bevakade mappen. Vill du bearbeta bara dessa filer nu?': 'Found {count} new media files in the watched folder. Process only these files now?',
 'Bevakningen kunde inte startas: {error}': 'Could not start watching: {error}',
 'Bevakningen av källmappen är avstängd.': 'Source folder watching is off.',
 'Välj en giltig källmapp innan du aktiverar bevakning.': 'Choose a valid source folder before enabling watch mode.',
 'Nya filer hittades': 'New files found',
 'Mappbevakning': 'Folder watch',
 'Den bevakade källmappen finns inte längre.': 'The watched source folder no longer exists.',
 'Inga nya filer': 'No new files',
 'Inga av de nya filerna kan bearbetas med de valda inställningarna.': 'None of the new files can be processed with the current settings.',
 'Efter bearbetning': 'After processing',
 'Behåll vald mappstruktur': 'Keep the selected folder structure',
 'Sortera i Bilder och Videor': 'Organize into Images and Videos',
 'Arbetsflöde: bearbeta och sortera resultaten i Bilder/Videor.': 'Workflow: process, then organize results into Images/Videos.',
 'Uppdatera alla Python-paket (starta om)…': 'Update all Python packages (restart)…',
    'Sök tyst efter nya versioner (2 ggr/dygn)': 'Silently check for updates twice a day',
    'Installerar release…': 'Installing release…',
    'Bearbetar %p% (%v/%m)': 'Processing %p% (%v/%m)',
    'Klart · %p% (%v/%m)': 'Done · %p% (%v/%m)',
    'Avbrutet · %p% (%v/%m)': 'Cancelled · %p% (%v/%m)',
    'Bearbetning klar': 'Processing complete',
    'Bearbetning avbruten': 'Processing cancelled',
    'Mappbearbetningen är klar för {total} filer. Kontrollera loggen för eventuella FEL, DELVIS eller HOPPADES ÖVER.': 'Folder processing is complete for {total} files. Check the log for any errors, partial results, or skipped files.',
    'Mappbearbetningen avbröts efter {done} av {total} filer. Kontrollera loggen.': 'Folder processing was cancelled after {done} of {total} files. Check the log.',
    'Ny GitHub-release {tag} finns tillgänglig ({local} → {remote}). Uppdatera nu? Appen startas om automatiskt efteråt.': 'A new GitHub release {tag} is available ({local} → {remote}). Update now? The app will restart automatically afterwards.',
    'Filer som ändrats:': 'Changed files:',
    '… och {count} till': '… and {count} more',
    'Commit-ID:t skiljer sig, men inga filer innehåller ändringar.': 'The commit ID differs, but the file contents are unchanged.',
    'Uppdateringen misslyckades. MediaForge startas inte om.': 'The update failed. MediaForge will not restart.',
    'Uppdateringskontrollen kunde inte genomföras.': 'The update check could not be completed.',
 'Uppdatering kräver en ren Git-kopia av MediaForge.': 'Updating requires a clean Git checkout of MediaForge.',
 'Den lokala grenen skiljer sig från releasen. Uppdateringen kan inte installeras säkert.': 'This branch differs from the release. Updating switches this working copy to the release tag in detached-HEAD mode. Your current branch and its commits are preserved.',
 'Detta stänger MediaForge och uppdaterar paketen i den gemensamma Python-installationen för ditt användarkonto. Andra program som använder samma Python kan också påverkas. Fortsätta?': 'This closes MediaForge and updates packages in the shared Python installation for your user account. Other programs using the same Python may also be affected. Continue?',
 'Sök efter uppdatering…': 'Check for updates…',
 'Detta stänger MediaForge och försöker uppdatera befintlig system-Python via systemets pakethanterare. En ny Python installeras inte. Fortsätta?': 'This will close MediaForge and try to update the existing system Python through its system package manager. No new Python runtime will be installed. Continue?',
 'Söker efter senaste release…': 'Checking for the latest release…',
 'MediaForge är redan uppdaterat.': 'MediaForge is already up to date.',
 'Kan inte uppdatera säkert eftersom den lokala grenen inte kan snabbspolas till releasen.': 'Cannot update safely because the local branch cannot fast-forward to the release.',
 'Git-arbetskopian innehåller ändringar. Spara, stash:a eller återställ dem innan uppdatering.': 'The Git worktree is not clean. Commit, stash, or discard changes before updating.',
 'Uppdatering tillgänglig: {local} → {remote}. Uppdatera nu? Endast snabbspolning tillåts.': 'Update available: {local} → {remote}. Update now? Only a fast-forward update is allowed.',
 'Uppdateringen är klar. Starta om MediaForge för att använda den nya versionen.': 'Update complete. Restart MediaForge to use the updated code.',
 'GitHub-uppdateringen misslyckades:': 'GitHub release update failed:',
 'Git saknas i PATH och uppdateraren kan därför inte verifiera arbetskopian. Installera Git eller använd en källkodsinstallation utan .git-mapp.': 'Git is not available in PATH, so the updater cannot verify this checkout. Install Git or use a source-archive installation without a .git folder.',
 'Git saknas i den här installationen. Endast appfiler ersätts; inställningar och användardata lämnas kvar. En tillfällig säkerhetskopia tas bort efter verifierad uppdatering.': 'Git is not installed in this copy. Only application files will be replaced; settings and user data are kept. A temporary backup is removed after the update is verified.',
 'Python-uppdatering' : 'Python update',
 'GitHub-uppdatering': 'GitHub update',
    'Den här kopian är redan nyare än senaste releasen ({tag}).': 'This checkout is already newer than the latest release ({tag}).',
    'MediaForge har redan senaste releasen ({tag}).': 'MediaForge already has the latest release ({tag}).',
 'En terminalemulator krävs för att uppdatera Python på Linux. Kör start_mediaforge.sh från en terminal.': 'A terminal emulator is required to update Python on this Linux system. Run start_mediaforge.sh from a terminal.',
 'Förstora, förbättra färger och skärp foton. Video kopieras utan bildförbättring.': 'Enlarge, enhance '
                                                                                     'colors and sharpen '
                                                                                     'photos. Videos are '
                                                                                     'copied without image '
                                                                                     'enhancement.',
 'Förbättra bilder (annars kopieras de oförändrade)': 'Enhance images (otherwise copy unchanged)',
 'Förstoring': 'Scale',
 'Skärpa': 'Sharpness',
 'Färgstyrka': 'Color',
 'Klarhet/kontrast': 'Clarity/contrast',
 'Behåll befintlig EXIF vid export (kan innehålla GPS/programnamn)': 'Keep existing EXIF on export (may '
                                                                     'include GPS/software name)',
 'Lägg till vattenstämpel': 'Add watermark',
 'Före/efter…': 'Before/after…',
 'Före/efter-jämförelse': 'Before/after comparison',
 'Före (original)': 'Before (original)',
 'Efter (förbättrad)': 'After (enhanced)',
 'Kunde inte skapa förbättrad version': 'Could not create enhanced version',
 'Text': 'Text',
 'Placering': 'Position',
 'Nere höger': 'Bottom right',
 'Nere vänster': 'Bottom left',
 'Upp höger': 'Top right',
 'Upp vänster': 'Top left',
 'Mitt': 'Center',
 'Opacitet': 'Opacity',
 'Sätt samma datum på alla filer': 'Set the same date for all files',
 'Flytta varje fils befintliga datum': 'Shift each file’s existing date',
 'Ändra EXIF/video-datum': 'Change EXIF/video date',
 'Ändra filens tidsstämpel (skapad där det stöds)': 'Change file timestamps (creation time where supported)',
 'Ta bort programnamn i metadata': 'Remove software name from metadata',
 'Radera ALL befintlig EXIF/metadata (datum skrivs tillbaka om valt)': 'Remove ALL existing EXIF/metadata '
                                                                       '(date is restored if selected)',
 'ExifTool rekommenderas för HEIC, PNG, RAW och video. Utan det krävs piexif för JPEG/TIFF.': 'ExifTool is '
                                                                                              'recommended '
                                                                                              'for HEIC, '
                                                                                              'PNG, RAW and '
                                                                                              'video. '
                                                                                              'Without it, '
                                                                                              'piexif is '
                                                                                              'required for '
                                                                                              'JPEG/TIFF.',
 'Mappjobb — kopior i arkivmappen': 'Folder job — copies in archive folder',
 'Mappjobb — rensade kopior i källmappen': 'Folder job — cleaned copies in source folder',
 'Mappjobb — skriv över originalen': 'Folder job — overwrite originals',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Originalen lämnas orörda; kopior sparas i arkivmappen.': 'All supported image and video files in the source folder are processed. Originals are untouched; copies are saved in the archive folder.',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Rensade kopior sparas bredvid källfilerna med suffixet _rensad.': 'All supported image and video files in the source folder are processed. Cleaned copies are saved beside the sources with the _rensad suffix.',
 'Alla stödda bild- och videofiler i källmappen bearbetas. Original ersätts först när en tillfällig kopia har rensats klart.': 'All supported image and video files in the source folder are processed. Originals are replaced only after a temporary copy has been cleaned successfully.',
 '⚙️ Bearbeta alla filer i mappen': '⚙️ Process all files in folder',
 'Rensa metadata och skriv över alla filer…': 'Clean metadata and overwrite all files…',
 'Filer och arkiv (originalen ändras aldrig)': 'Files and archive (originals are never changed)',
 'Källmapp': 'Source folder',
 'Arkivmapp': 'Archive folder',
 '📁 Välj…': '📁 Browse…',
 'Undermappar': 'Subfolders',
 'Bevara mappstruktur': 'Preserve folder structure',
 'Skriv över arkivfiler': 'Overwrite archive files',
 'Ljust/mörkt tema': 'Light/dark theme',
 'Exportera logg': 'Export log',
 'Bearbeta kopior': 'Process copies',
 '⏹ Avbryt': '⏹ Cancel',
 'Starta automatiskt vid inloggning': 'Start automatically at sign-in',
 '📁 Välj mapp…': '📁 Choose folder…',
 'Ta med undermappar': 'Include subfolders',
 'Rensa EXIF/metadata (GPS, kameradata m.m.)': 'Remove EXIF/metadata (GPS, camera data, etc.)',
 'Bildmapp': 'Image folder',
 'Spara kopior i': 'Save copies to',
 'Importera en hel mapp och skapa optimerade kopior. Originalen ändras aldrig.': 'Import an entire folder '
                                                                                 'and create optimized '
                                                                                 'copies. Originals are '
                                                                                 'never changed.',
 'JPG kopieras utan omkodning för att bevara bildkvaliteten; PNG/TIFF optimeras förlustfritt och WEBP kodas förlustfritt.': 'JPG '
                                                                                                                            'files '
                                                                                                                            'are '
                                                                                                                            'copied '
                                                                                                                            'without '
                                                                                                                            're-encoding '
                                                                                                                            'to '
                                                                                                                            'preserve '
                                                                                                                            'quality; '
                                                                                                                            'PNG/TIFF '
                                                                                                                            'are '
                                                                                                                            'optimized '
                                                                                                                            'losslessly '
                                                                                                                            'and '
                                                                                                                            'WEBP '
                                                                                                                            'uses '
                                                                                                                            'lossless '
                                                                                                                            'encoding.',
 'OBS: För JPG bevaras den ursprungliga bildströmmen, så storleken minskar främst genom att metadata rensas. PNG/TIFF kan bli mindre genom förlustfri optimering.': 'Note: '
                                                                                                                                                                    'JPG '
                                                                                                                                                                    'image '
                                                                                                                                                                    'data '
                                                                                                                                                                    'is '
                                                                                                                                                                    'preserved, '
                                                                                                                                                                    'so '
                                                                                                                                                                    'size '
                                                                                                                                                                    'reduction '
                                                                                                                                                                    'mainly '
                                                                                                                                                                    'comes '
                                                                                                                                                                    'from '
                                                                                                                                                                    'removing '
                                                                                                                                                                    'metadata. '
                                                                                                                                                                    'PNG/TIFF '
                                                                                                                                                                    'may '
                                                                                                                                                                    'shrink '
                                                                                                                                                                    'through '
                                                                                                                                                                    'lossless '
                                                                                                                                                                    'optimization.',
 '⚡ Optimera bildmapp': '⚡ Optimize image folder',
 'Konvertera en mapp med videor till MP4/H.264 med FFmpeg. Källfilerna lämnas orörda.': 'Convert a folder of '
                                                                                        'videos to MP4/H.264 '
                                                                                        'with FFmpeg. Source '
                                                                                        'files remain '
                                                                                        'untouched.',
 'Videomapp': 'Video folder',
 'Högsta upplösning': 'Maximum resolution',
 'Kvalitet (CRF; lägre = bättre/större)': 'Quality (CRF; lower = better/larger)',
 'Kräver FFmpeg i PATH. Kodning använder H.264/AAC och kan minska filstorlek, men är en omkodning med viss kvalitetsförlust.': 'Requires '
                                                                                                                               'FFmpeg '
                                                                                                                               'in '
                                                                                                                               'PATH. '
                                                                                                                               'H.264/AAC '
                                                                                                                               'encoding '
                                                                                                                               'can '
                                                                                                                               'reduce '
                                                                                                                               'file '
                                                                                                                               'size, '
                                                                                                                               'but '
                                                                                                                               're-encoding '
                                                                                                                               'may '
                                                                                                                               'reduce '
                                                                                                                               'quality.',
 '🔄 Konvertera videomapp till MP4': '🔄 Convert video folder to MP4',
 'Samla musikfiler i en DVD-5-kompatibel mapp och skapa en ISO-avbildning om ett ISO-verktyg finns installerat.': 'Collect '
                                                                                                                  'music '
                                                                                                                  'files '
                                                                                                                  'in '
                                                                                                                  'a '
                                                                                                                  'DVD-5-compatible '
                                                                                                                  'folder '
                                                                                                                  'and '
                                                                                                                  'create '
                                                                                                                  'an '
                                                                                                                  'ISO '
                                                                                                                  'image '
                                                                                                                  'if '
                                                                                                                  'an '
                                                                                                                  'ISO '
                                                                                                                  'tool '
                                                                                                                  'is '
                                                                                                                  'installed.',
 'Detta är en data-DVD med musikfiler – inte en DVD-Video för alla DVD-spelare. Välj/bränn ISO som skivavbildning, eller bränn mappen som data-DVD.': 'This '
                                                                                                                                                      'is '
                                                                                                                                                      'a '
                                                                                                                                                      'data '
                                                                                                                                                      'DVD '
                                                                                                                                                      'containing '
                                                                                                                                                      'music '
                                                                                                                                                      'files, '
                                                                                                                                                      'not '
                                                                                                                                                      'a '
                                                                                                                                                      'DVD-Video '
                                                                                                                                                      'for '
                                                                                                                                                      'all '
                                                                                                                                                      'DVD '
                                                                                                                                                      'players. '
                                                                                                                                                      'Burn '
                                                                                                                                                      'the '
                                                                                                                                                      'ISO '
                                                                                                                                                      'as '
                                                                                                                                                      'a '
                                                                                                                                                      'disc '
                                                                                                                                                      'image, '
                                                                                                                                                      'or '
                                                                                                                                                      'burn '
                                                                                                                                                      'the '
                                                                                                                                                      'folder '
                                                                                                                                                      'as '
                                                                                                                                                      'a '
                                                                                                                                                      'data '
                                                                                                                                                      'DVD.',
 'Musikmapp': 'Music folder',
 'Utmatningsmapp': 'Output folder',
 'Ta med undermappar (filer samlas i skivans rot)': 'Include subfolders (files are placed in the disc root)',
 'Stödjer MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WMA och AIFF. DVD-5 rymmer cirka 4,7 GB.': 'Supports MP3, '
                                                                                          'WAV, FLAC, M4A, '
                                                                                          'AAC, OGG, OPUS, '
                                                                                          'WMA and AIFF. A '
                                                                                          'DVD-5 holds about '
                                                                                          '4.7 GB.',
 'Händelser från alla flikar sparas också automatiskt till en roterande loggfil.': 'Events from all tabs are '
                                                                                   'also saved automatically '
                                                                                   'to a rotating log file.',
 'Exportera hela loggen…': 'Export full log…',
 'Direkta HTTPS-länkar till bildfiler. En länk per rad; stöder JPG, PNG, WEBP, AVIF och HEIC.': 'Direct '
                                                                                                'HTTPS links '
                                                                                                'to image '
                                                                                                'files. One '
                                                                                                'link per '
                                                                                                'line; '
                                                                                                'supports '
                                                                                                'JPG, PNG, '
                                                                                                'WEBP, AVIF '
                                                                                                'and HEIC.',
 'Basmapp:': 'Base folder:',
 'Bilderna sparas som JPEG i undermappen “Direkta bilder” i vald basmapp.': 'Images are saved as JPEG in a '
                                                                            '“Direct images” subfolder in '
                                                                            'the selected base folder.',
 'JPEG-kvalitet': 'JPEG quality',
 'Hämta webbbilder som JPEG': 'Download web images as JPEG',
 'Klistra in Blocket-annonser från /mobility/item/ eller /recommerce/forsale/item/, en per rad. Varje annons får en mapp med sin titel.': 'Paste '
                                                                                                                                          'Blocket '
                                                                                                                                          'ad '
                                                                                                                                          'links '
                                                                                                                                          '(/mobility/item/ '
                                                                                                                                          'or '
                                                                                                                                          '/recommerce/forsale/item/), '
                                                                                                                                          'one '
                                                                                                                                          'per '
                                                                                                                                          'line. '
                                                                                                                                          'Each '
                                                                                                                                          'ad '
                                                                                                                                          'gets '
                                                                                                                                          'a '
                                                                                                                                          'folder '
                                                                                                                                          'named '
                                                                                                                                          'after '
                                                                                                                                          'its '
                                                                                                                                          'title.',
 'Spara i:': 'Save to:',
 'Använd bara bilder du har rätt att spara/använda. Ingen inloggning eller åtkomstspärr kringgås.': 'Only '
                                                                                                    'download '
                                                                                                    'images '
                                                                                                    'you '
                                                                                                    'have '
                                                                                                    'permission '
                                                                                                    'to use. '
                                                                                                    'The app '
                                                                                                    'does '
                                                                                                    'not '
                                                                                                    'bypass '
                                                                                                    'logins '
                                                                                                    'or '
                                                                                                    'access '
                                                                                                    'restrictions.',
 'Hämta alla galleribilder som JPEG': 'Download all gallery images as JPEG',
 'Lägg till bilder…': 'Add images…',
 'Rensa listan': 'Clear list',
 '🖼️ Konvertera till JPEG': '🖼️ Convert to JPEG',
 'Avbryt konvertering': 'Cancel conversion',
 'Konvertera AVIF, HEIC och HEIF till JPEG. Originalfilerna sparas oförändrade.': 'Convert AVIF, HEIC and '
                                                                                  'HEIF to JPEG. Original '
                                                                                  'files remain untouched.',
 'Spara JPEG-kopior i:': 'Save JPEG copies to:',
 'Bevara EXIF och färgprofil (kan innehålla GPS)': 'Keep EXIF and color profile (may include GPS)',
 'Genomskinliga områden får vit bakgrund. Samma filnamn får automatiskt nytt löpnummer.': 'Transparent areas '
                                                                                          'get a white '
                                                                                          'background. '
                                                                                          'Duplicate '
                                                                                          'filenames receive '
                                                                                          'an automatic '
                                                                                          'number.',
 'Öppna ett foto. Dra över förhandsvisningen för att markera ett område att klippa ut.': 'Open a photo. Drag '
                                                                                         'on the preview to '
                                                                                         'select an area to '
                                                                                         'crop.',
 'Spara kopia använder förstoring, skärpa, färg och klarhet från fliken Bildförbättring. Originalet påverkas inte.': 'Save '
                                                                                                                     'Copy '
                                                                                                                     'uses '
                                                                                                                     'scale, '
                                                                                                                     'sharpness, '
                                                                                                                     'color '
                                                                                                                     'and '
                                                                                                                     'clarity '
                                                                                                                     'from '
                                                                                                                     'Photo '
                                                                                                                     'Enhancement. '
                                                                                                                     'The '
                                                                                                                     'original '
                                                                                                                     'is '
                                                                                                                     'not '
                                                                                                                     'affected.',
 'Dra en mapp hit eller välj mapp…': 'Drop a folder here or choose one…',
 'Välj mapp med bilder…': 'Choose image folder…',
 'Välj mapp med videor…': 'Choose video folder…',
 'Välj mapp med musik…': 'Choose music folder…',
 'Välj en basmapp; varje annons får en undermapp med sin titel': 'Choose a base folder; each ad gets a '
                                                                 'subfolder named after its title',
 '1× (bara färg/skärpa)': '1× (color/sharpness only)',
 '+ Lägg till': '+ Add',
 '− Dra ifrån': '− Subtract',
 'Behåll originalstorlek': 'Keep original size',
 '1080p': '1080p',
 '720p': '720p',
 'Välj basmapp för webbbilder': 'Choose a base folder for web images',
 'Välj bildmapp': 'Choose image folder',
 'Välj AVIF/HEIC-bilder': 'Choose AVIF/HEIC images',
 'AVIF/HEIC (*.avif *.heic *.heif)': 'AVIF/HEIC (*.avif *.heic *.heif)',
 'Välj JPEG-mapp': 'Choose JPEG folder',
 'Öppna foto': 'Open photo',
 'Bilder (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp)': 'Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff '
                                                          '*.bmp)',
 'Spara redigerad kopia': 'Save edited copy',
 'PNG (*.png);;JPEG (*.jpg);;WEBP (*.webp)': 'PNG (*.png);;JPEG (*.jpg);;WEBP (*.webp)',
 'Välj källmapp': 'Choose source folder',
 'Välj arkivmapp': 'Choose archive folder',
 'Spara logg': 'Save log',
 'Text (*.txt)': 'Text (*.txt)',
 'Ohanterat fel': 'Unhandled error',
 'Ogiltig mapp': 'Invalid folder',
 'Välj en giltig videomapp och en separat målmapp utanför källmappen.': 'Choose a valid video folder and a '
                                                                        'separate destination outside the '
                                                                        'source folder.',
 'Välj en giltig bildmapp och en separat målmapp utanför källmappen.': 'Choose a valid image folder and a '
                                                                       'separate destination outside the '
                                                                       'source folder.',
 'Välj en giltig musikmapp och en separat utmatningsmapp utanför källmappen.': 'Choose a valid music folder '
                                                                               'and a separate output folder '
                                                                               'outside the source folder.',
 'Ogiltig länk': 'Invalid link',
 'Sparat': 'Saved',
 'Kunde inte spara': 'Could not save',
 'Saknade tillägg': 'Missing packages',
 'Vill du installera saknade frivilliga Python-tillägg?\\n': 'Install missing optional Python packages?\\n',
 'Ingenting installeras utan ditt godkännande.': 'Nothing is installed without your approval.',
 'Python-tillägg': 'Python packages',
 'Installera/uppdatera Pillow, pillow-heif och piexif?\\nDetta använder samma Python-miljö som appen.\\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': 'Install/update '
                                                                                                                                                                                         'Pillow, '
                                                                                                                                                                                         'pillow-heif '
                                                                                                                                                                                         'and '
                                                                                                                                                                                         'piexif?\\nThis '
                                                                                                                                                                                         'uses '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'same '
                                                                                                                                                                                         'Python '
                                                                                                                                                                                         'environment '
                                                                                                                                                                                         'as '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app.\\nPyQt6 '
                                                                                                                                                                                         'cannot '
                                                                                                                                                                                         'be '
                                                                                                                                                                                         'safely '
                                                                                                                                                                                         'updated '
                                                                                                                                                                                         'while '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app '
                                                                                                                                                                                         'is '
                                                                                                                                                                                         'running; '
                                                                                                                                                                                         'update '
                                                                                                                                                                                         'it '
                                                                                                                                                                                         'after '
                                                                                                                                                                                         'closing '
                                                                                                                                                                                         'the '
                                                                                                                                                                                         'app.',
 'Välj länkar': 'Choose links',
 'Ange bildlänkar och en basmapp.': 'Enter image links and a base folder.',
 'Fel länkar': 'Invalid links',
 'Använd direkta HTTPS-bildlänkar här. Blocket-annonser hör hemma i Blocket-fliken.': 'Use direct HTTPS '
                                                                                      'image links here. '
                                                                                      'Blocket ads belong in '
                                                                                      'the Blocket tab.',
 'Ange länkar': 'Enter links',
 'Ange minst en annonslänk.': 'Enter at least one ad link.',
 'Använd Blocket-annonslänkar här. Direkta bilder hör hemma i Webbbilder-fliken.': 'Use Blocket ad links '
                                                                                   'here. Direct image links '
                                                                                   'belong in the Web Images '
                                                                                   'tab.',
 'Kunde inte öppna mappen': 'Could not open folder',
 'Välj bilder': 'Choose images',
 'Välj bilder och målmapp först.': 'Choose images and a destination folder first.',
 'Klipp': 'Crop',
 'Dra en tydlig markering på bilden först.': 'Draw a clear selection on the image first.',
 'Välj foto': 'Choose photo',
 'Öppna ett foto först.': 'Open a photo first.',
 'Original': 'Original',
 'Välj ett annat filnamn så originalet inte skrivs över.': 'Choose a different filename so the original is '
                                                           'not overwritten.',
 'Klart': 'Done',
 'Sparad:': 'Saved:',
 'Fel': 'Error',
 'Skriv över?': 'Overwrite?',
 'Välj en giltig källmapp och arkivmapp.': 'Choose a valid source folder and archive folder.',
 'Inga filer': 'No files',
 'Inga bilder eller videor hittades.': 'No images or videos were found.',
 'Arkivmappen måste skilja sig från källmappen.': 'The archive folder must be different from the source '
                                                  'folder.',
 'Loggfel': 'Log error',
 'Autostart kunde inte ändras': 'Could not change startup setting',
 'Installationsfel': 'Installation error',
 'Installation': 'Installation',
 'Klart. Starta om appen för att aktivera tilläggen.': 'Done. Restart the app to activate the packages.',
 'Installationen misslyckades.': 'Installation failed.',
 'Installera saknade frivilliga Python-tillägg?': 'Install missing optional Python packages?',
 'Vill du installera/uppdatera Pillow, pillow-heif och piexif?': 'Install/update Pillow, pillow-heif and '
                                                                 'piexif?',
 '\nDetta använder samma Python-miljö som appen.\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': '\n'
                                                                                                                                   'This '
                                                                                                                                   'uses '
                                                                                                                                   'the '
                                                                                                                                   'same '
                                                                                                                                   'Python '
                                                                                                                                   'environment '
                                                                                                                                   'as '
                                                                                                                                   'the '
                                                                                                                                   'app.\n'
                                                                                                                                   'PyQt6 '
                                                                                                                                   'cannot '
                                                                                                                                   'be '
                                                                                                                                   'safely '
                                                                                                                                   'updated '
                                                                                                                                   'while '
                                                                                                                                   'the '
                                                                                                                                   'app '
                                                                                                                                   'is '
                                                                                                                                   'running; '
                                                                                                                                   'update '
                                                                                                                                   'it '
                                                                                                                                   'after '
                                                                                                                                   'closing '
                                                                                                                                   'the '
                                                                                                                                   'app.',
 'Skriv över': 'Overwrite',
 ' dagar': ' days',
 ' timmar': ' hours',
 ' minuter': ' minutes',
 ' sekunder': ' seconds',
 'Installera/uppdatera Pillow, pillow-heif och piexif?\nDetta använder samma Python-miljö som appen.\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.': 'Install/update '
                                                                                                                                                                                       'Pillow, '
                                                                                                                                                                                       'pillow-heif '
                                                                                                                                                                                       'and '
                                                                                                                                                                                       'piexif?\n'
                                                                                                                                                                                       'This '
                                                                                                                                                                                       'uses '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'same '
                                                                                                                                                                                       'Python '
                                                                                                                                                                                       'environment '
                                                                                                                                                                                       'as '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app.\n'
                                                                                                                                                                                       'PyQt6 '
                                                                                                                                                                                       'cannot '
                                                                                                                                                                                       'be '
                                                                                                                                                                                       'safely '
                                                                                                                                                                                       'updated '
                                                                                                                                                                                       'while '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app '
                                                                                                                                                                                       'is '
                                                                                                                                                                                       'running; '
                                                                                                                                                                                       'update '
                                                                                                                                                                                       'it '
                                                                                                                                                                                       'after '
                                                                                                                                                                                       'closing '
                                                                                                                                                                                       'the '
                                                                                                                                                                                       'app.',
 'Autostart is supported on Windows, macOS and Linux only.': 'Autostart stöds bara på Windows, macOS och '
                                                             'Linux.',
 'Output folder restricted': 'Output folder restricted',
 'Utdata måste sparas under MediaForge-appens mapp.': 'All generated files must be saved inside the '
                                                      'MediaForge application folder.'})

UI_TRANSLATIONS.update({
    'Dubblettfinnare': 'Duplicate finder',
    'Ljud från video': 'Audio from video',
    'Hitta identiska filer med SHA-256 och visuellt liknande bilder med perceptuell hash. Inga filer ändras under skanningen.': 'Find identical files with SHA-256 and visually similar images with perceptual hashes. No files are changed during scanning.',
    'Välj mapp att skanna…': 'Choose a folder to scan…',
    'Skanna mapp': 'Folder to scan',
    'Välj skanningsmapp': 'Choose scan folder',
    'Likhetströskel (0–20; lägre = striktare)': 'Similarity threshold (0–20; lower is stricter)',
    'Välj minst en fil att behålla i varje grupp. Omarkerade kopior flyttas till appens karantänmapp; inget raderas permanent.': 'Choose at least one file to keep in each group. Unchecked copies are moved to the app quarantine; nothing is permanently deleted.',
 '🔍 Skanna efter dubbletter': '🔍 Scan for duplicates',
 'Skanna datorn efter bild-/videodubbletter…': 'Scan the computer for image/video duplicates…',
 'INFO: Letar efter bild- och videofiler i de valda diskarna…': 'INFO: Searching selected drives for image and video files…',
 'Skanna alla tillgängliga diskar efter bild- och videofiler? Stora diskar kan ta lång tid. Skanningen läser filer men ändrar ingenting.': 'Scan all available drives for image and video files? Large drives may take a long time. Scanning reads files but changes nothing.',
 'Hittade inga tillgängliga diskar att skanna.': 'No available drives were found to scan.',
 'Tillgängliga rötter: {roots}': 'Available roots: {roots}',
 'Avbryt skanning': 'Cancel scan',
    'Flytta omarkerade till karantän…': 'Move unchecked files to quarantine…',
    'Avbryt flytt': 'Cancel move',
    'Skannar filer…': 'Scanning files…',
    'Skanningen avbröts.': 'Scan cancelled.',
    'Hittade {groups} grupper med {files} filer.': 'Found {groups} groups with {files} files.',
    'Inga dubbletter hittades.': 'No duplicates found.',
    'Välj filer att behålla': 'Choose files to keep',
    'Markera minst en fil att behålla i varje dubblettgrupp.': 'Select at least one file to keep in every duplicate group.',
    'Inga filer valda': 'No files selected',
    'Avmarkera kopior som ska flyttas till karantän först.': 'Uncheck copies to move to quarantine first.',
    'Flytta {count} omarkerade filer till karantän under MediaForge_Data/Output/Duplicates? Filerna kan återställas manuellt därifrån.': 'Move {count} unchecked files to quarantine under MediaForge_Data/Output/Duplicates? You can restore them manually from there.',
    'Bekräfta karantänflytt': 'Confirm quarantine move',
    'Flytt till karantän klar: {moved} flyttade, {failed} fel.': 'Quarantine move finished: {moved} moved, {failed} errors.',
    'Identiska filer': 'Exact duplicate files',
    'Visuellt liknande bilder': 'Visually similar images',
    'Grupp': 'Group',
    'Behåll': 'Keep',
    'Fil': 'File',
    'Matchning': 'Match type',
    'Välj mapp med videor…': 'Choose a video folder…',
    'Spara nya filer i': 'Save new files to',
    'Ljudformat': 'Audio format',
    'Extrahera ljud från videor': 'Extract audio from videos',
    'Ta bort ljudspår och spara videokopia': 'Remove audio and save a video copy',
    'Extrahera ljud till MP3, WAV eller FLAC, eller skapa en videokopia där ljudspåren tas bort. Originalfilerna lämnas orörda.': 'Extract audio to MP3, WAV, or FLAC, or create a video copy with its audio tracks removed. Original files are left untouched.',
    'Ljudextrahering konverterar ljudspåret till valt format. Borttagning kopierar videospåret utan omkodning och utan ljudspår. Kräver FFmpeg.': 'Audio extraction converts the audio track to the selected format. Removing audio copies the video stream without re-encoding or audio. Requires FFmpeg.',
    'Välj en giltig videomapp och en målmapp som inte innehåller källmappen och inte ligger inuti den.': 'Choose a valid video folder and a destination that neither contains nor is inside the source folder.',
    'Välj en giltig videomapp.': 'Choose a valid video folder.',
    'Välj en giltig mapp att skanna.': 'Choose a valid folder to scan.',
    'Extraherar ljud från': 'Extracting audio from',
    'Tar bort ljudspår från': 'Removing audio from',
    'Skanningen avbröts.': 'The scan was cancelled.',
    'Färgprofiler': 'Color profiles',
    'Konvertera bilder mellan sRGB, Display P3 och Adobe RGB (1998). Inbäddade profiler används automatiskt; för omärkta bilder väljer du antagen källprofil.': 'Convert images between sRGB, Display P3, and Adobe RGB (1998). Embedded profiles are used automatically; choose an assumed source profile for untagged images.',
    'Antagen profil för bilder utan inbäddad profil': 'Assumed profile for images without an embedded profile',
    'Konvertera till': 'Convert to',
    'Bilder sparas i samma filformat. Qt måste ha stöd för bildformatet. Konvertering kan ändra pixelvärden och metadata kanske inte följer med; originalfilerna behålls.': 'Images are saved in the same file format. Qt must support that image format. Pixel values may change and metadata might not be retained; originals are preserved.',
    '🎨 Konvertera färgprofiler': '🎨 Convert color profiles',
    'Välj en giltig bildmapp.': 'Choose a valid image folder.',
    'Välj en giltig bildmapp och en målmapp som är skild från källmappen.': 'Choose a valid image folder and a destination separate from the source folder.',
    'Videostabilisering': 'Video stabilization',
    'Stabilisera skakiga videor med FFmpeg deshake och spara H.264-kopior. Omkodning kan påverka kvalitet och tar tid; originalen ändras inte.': 'Stabilize shaky videos with FFmpeg deshake and save H.264 copies. Re-encoding takes time and may affect quality; originals are unchanged.',
    'Styrka': 'Strength',
    'Mild': 'Mild',
    'Normal': 'Normal',
    'Stark': 'Strong',
    '🎥 Stabilisera videomapp': '🎥 Stabilize video folder',
    'Ljudförbättring': 'Audio enhancement',
    'Normalisera ljudstyrka med EBU-loudness-normalisering eller minska konstant bakgrundsbrus. Ljud bearbetas med FFmpeg; videospåret kopieras utan omkodning.': 'Normalize loudness with EBU loudness normalization or reduce steady background noise. Audio is processed with FFmpeg; video streams are copied without re-encoding.',
    'Välj mapp med ljud eller video…': 'Choose an audio or video folder…',
    'Spara bearbetade kopior i': 'Save processed copies to',
    'Brusreducering kan påverka ljudkvaliteten. Resultat sparas som nya filer; originalen lämnas orörda.': 'Noise reduction can affect audio quality. Results are saved as new files; originals are left untouched.',
    '🔊 Normalisera ljudvolym': '🔊 Normalize audio loudness',
    'Minska bakgrundsbrus': 'Reduce background noise',
    'Välj en giltig ljud- eller videomapp.': 'Choose a valid audio or video folder.',
    'Välj en giltig källmapp och en separat målmapp.': 'Choose a valid source folder and a separate destination folder.',
    'Codec-rapport': 'Codec report',
    'Läs teknisk information om ljud- och videofiler med ffprobe (installeras tillsammans med FFmpeg).': 'Inspect technical details of audio and video files using ffprobe (installed with FFmpeg).',
    'Välj mapp med mediafiler…': 'Choose a folder with media files…',
    '📊 Skapa codec-rapport': '📊 Create codec report',
    'Exportera CSV…': 'Export CSV…',
    'Exportera codec-rapport': 'Export codec report',
    'Export klar': 'Export complete',
    'CSV sparad:': 'CSV saved:',
    'Exportfel': 'Export error',
    'Container': 'Container',
    'Längd': 'Duration',
    'Video-codec': 'Video codec',
    'Upplösning': 'Resolution',
    'Bildfrekvens': 'Frame rate',
    'Video-bitrate': 'Video bitrate',
    'Ljud-codec': 'Audio codec',
    'Ljudformat': 'Audio format',
    'Ljud-bitrate': 'Audio bitrate',
    'Fel': 'Error',
    'Videostabilisering avbruten.': 'Video stabilization cancelled.',
    'Ljudbearbetning avbruten.': 'Audio processing cancelled.',
    'Färgprofilkonvertering avbruten.': 'Color profile conversion cancelled.',
    'Inga stödda bilder hittades.': 'No supported images found.',
    'Inga ljud- eller videofiler hittades.': 'No audio or video files were found.',
    'Codec-rapport avbruten.': 'Codec report cancelled.',
    'Videostabilisering avbruten': 'Video stabilization cancelled',
    'Ljudbearbetning': 'Audio processing',
    'Codec-rapport klar.': 'Codec report complete.',
    'Stabiliserad kopia:': 'Stabilized copy:',
    'Normaliserad:': 'Normalized:',
    'Brusreducerad:': 'Noise reduced:',
})

UI_TRANSLATIONS.update({
    'Bildbibliotek': 'Photo library',
    'Öppna en bildmapp och bläddra bland originalen. Bilder kopieras eller ändras inte.': 'Open a folder and browse the originals. Images are not copied or modified.',
    'Bildmapp': 'Image folder',
    '📂 Öppna bildmapp…': '📂 Open image folder…',
    '🔄 Uppdatera lista': '🔄 Refresh list',
    'Inkludera undermappar': 'Include subfolders',
    'Föregående': 'Previous',
    'Nästa': 'Next',
    'Helskärm': 'Full screen',
    'Skriv ut…': 'Print…',
    'Välj en bildmapp att bläddra i.': 'Choose an image folder to browse.',
    'Skannar bildmappen…': 'Scanning image folder…',
    'Inga bilder hittades.': 'No images found.',
    'Bilder hittade: {count}': 'Images found: {count}',
    'Välj en bild från listan.': 'Select an image from the list.',
    'Bild {current} av {total} · {name} · {width} × {height}': 'Image {current} of {total} · {name} · {width} × {height}',
    'Bild {current} av {total} · {name} · ←/→ · Esc': 'Image {current} of {total} · {name} · ←/→ · Esc',
    'Kunde inte läsa mappen:': 'Could not read folder:',
    'Kunde inte visa bilden:': 'Could not display image:',
    'Välj en bild först.': 'Select an image first.',
    'Välj en bild': 'Choose an image',
    'Kunde inte starta vald skrivare.': 'Could not start the selected printer.',
    'Utskrift avbruten.': 'Printing cancelled.',
    'Kunde inte skriva ut bilden:': 'Could not print image:',
    'Skickat till skrivaren: {name}': 'Sent to printer: {name}',
    'Välj en giltig bildmapp.': 'Choose a valid image folder.',
    'Bildformat som stöds: JPEG, PNG, WEBP, TIFF, BMP, GIF, SVG samt HEIC/HEIF/AVIF med pillow-heif.': 'Supported formats: JPEG, PNG, WEBP, TIFF, BMP, GIF, SVG, and HEIC/HEIF/AVIF with pillow-heif.',
})

UI_TRANSLATIONS.update({
    'Jämför vald grupp…': 'Compare selected group…',
    'Jämför dubbletter': 'Compare duplicates',
    'Dubblettgrupp {group} · {count} filer': 'Duplicate group {group} · {count} files',
    'Jämför filerna; bildgrupper visas sida vid sida. Markera vilka filer du vill behålla. Omarkerade flyttas till karantän först efter separat bekräftelse.': 'Compare files; image groups are shown side by side. Mark which files to keep. Unchecked files are moved to quarantine only after a separate confirmation.',
    'Behåll den här filen': 'Keep this file',
    'Behåll bara denna': 'Keep only this one',
    'Behåll alla i gruppen': 'Keep all in this group',
    'Klar': 'Done',
    'Ingen bildförhandsvisning för den här filtypen.': 'No image preview is available for this file type.',
    'Förhandsvisning kunde inte läsas:': 'Could not load preview:',
    '{size} byte · ändrad {date}': '{size} bytes · modified {date}',
    '{width} × {height} · {size} byte · ändrad {date}': '{width} × {height} · {size} bytes · modified {date}',
})

UI_TRANSLATIONS.update({
    'Bildspel → MP4': 'Slideshow → MP4',
    'Välj bilder, dra dem till önskad ordning och skapa ett MP4-bildspel med valfri övergång och musik. Bilder beskärs inte; olika bildformat får svarta kanter.': 'Select images, drag them into the desired order, and create an MP4 slideshow with an optional transition and music. Images are not cropped; different aspect ratios get black bars.',
    'Valda bilder (dra för att ändra ordning)': 'Selected images (drag to reorder)',
    'Välj bilder…': 'Choose images…',
    'Ta bort valda': 'Remove selected',
    'Rensa lista': 'Clear list',
    'Bildlängd (sekunder)': 'Duration per image (seconds)',
    'Övergång': 'Transition',
    'Ingen övergång': 'None',
    'Tona': 'Fade',
    'Svep vänster': 'Wipe left',
    'Skjut vänster': 'Slide left',
    'Övergångstid (sekunder)': 'Transition duration (seconds)',
    'Videostorlek': 'Video size',
    'Full HD · 1920 × 1080': 'Full HD · 1920 × 1080',
    'HD · 1280 × 720': 'HD · 1280 × 720',
    'Kvadrat · 1080 × 1080': 'Square · 1080 × 1080',
    'Musik (valfritt)': 'Music (optional)',
    'Välj en ljudfil…': 'Choose an audio file…',
    'Välj musik…': 'Choose music…',
    'Utdatafil (MP4)': 'Output file (MP4)',
    '💾 Spara som…': '💾 Save as…',
    'Spara bildspel': 'Save slideshow',
    'Kräver FFmpeg. HEIC/HEIF/AVIF kräver pillow-heif. Musik loopas vid behov och kapas till videons längd. Exporten kodas som H.264/AAC; originalbilder och musik ändras inte.': 'Requires FFmpeg. HEIC/HEIF/AVIF need pillow-heif. Music loops if needed and is trimmed to the video duration. The export uses H.264/AAC; original images and music are unchanged.',
    '🎞️ Skapa bildspel': '🎞️ Create slideshow',
    'Inga bilder valda': 'No images selected',
    'Välj minst en bild till bildspelet.': 'Choose at least one image for the slideshow.',
    'Ogiltig bildfil': 'Invalid image file',
    'En eller flera valda bildfiler kan inte hittas.': 'One or more selected image files could not be found.',
    'Ogiltig utdatafil': 'Invalid output file',
    'Välj ett filnamn som slutar på .mp4.': 'Choose a filename ending in .mp4.',
    'Ogiltig musikfil': 'Invalid music file',
    'Välj en giltig ljudfil eller rensa musikfältet.': 'Choose a valid audio file or clear the music field.',
    'Bekräfta ersättning': 'Confirm replacement',
    'Filen finns redan. Vill du ersätta den när det nya bildspelet är klart?': 'The file already exists. Replace it when the new slideshow is complete?',
    'Bilderna är klara; FFmpeg skapar MP4-filen…': 'Images are ready; FFmpeg is creating the MP4…',
    'Bildspel avbrutet.': 'Slideshow cancelled.',
    'MediaForge-startaren saknas. Autostart använder inte .pyw-filen eftersom den kan visa Python-ikonen.': 'The MediaForge launcher is missing. Autostart will not use the .pyw file because it may show a Python icon.',
    'MediaForge-startaren start_mediaforge.sh saknas. Autostart använder inte .pyw-filen.': 'The MediaForge start_mediaforge.sh launcher is missing. Autostart will not use the .pyw file.',
    'Loggfil:': 'Log file:',
    'Fellogg:': 'Error log:',
    'Öppna fellogg': 'Open error log',
    'Felloggen kunde inte öppnas:': 'Could not open the error log:',
    'Öppna MediaForge': 'Open MediaForge',
    'Avsluta MediaForge': 'Quit MediaForge',
    'Resultatläge': 'Output mode',
    'Spara bearbetade kopior i arkivmappen': 'Save processed copies in archive folder',
    'Spara ny _rensad-kopia i källmappen': 'Save a new _rensad copy in source folder',
    'Skriv över originalfiler i källmappen': 'Overwrite original files in source folder',
    'Ersätt tidigare _rensad-kopior': 'Replace existing _cleaned copies',
    'Filer och resultat (nya kopior i källmappen)': 'Files and output (new copies in source folder)',
    'Filer och resultat (originalen skrivs över)': 'Files and output (originals will be overwritten)',
    'Välj full metadatarensning innan du sparar i källmappen.': 'Select full metadata removal before saving in the source folder.',
    'Skriv över originalfilerna? Detta kan inte ångras. MediaForge skapar en tillfällig kopia och ersätter varje original först när rensningen lyckats.': 'Overwrite the original files? This cannot be undone. MediaForge creates a temporary copy and replaces each original only after cleanup succeeds.',
    'Bekräfta överskrivning': 'Confirm overwrite',
    'Originalfiler skrivs över': 'Original files will be overwritten',
    'Rensa metadata och skriv över…': 'Remove metadata and overwrite…',
    'Originalen ersätts efter lyckad rensning. Misslyckade filer lämnas orörda.': 'Originals are replaced after successful cleanup. Files that fail are left unchanged.',
    'Bildförbättring används bara när resultatet sparas i arkivmappen.': 'Image enhancement is only used when saving to the archive folder.',
    'Originalen lämnas orörda; resultat sparas i den valda arkivmappen.': 'Originals remain untouched; results are saved in the selected archive folder.',
    'Nya rensade kopior får suffixet _rensad och sparas bredvid källfilerna.': 'New cleaned copies get the _rensad suffix and are saved beside the source files.',
    'Original ersätts först när en tillfällig kopia har rensats klart.': 'Originals are replaced only after a temporary copy has been cleaned successfully.',
    'Fil': 'File',
    'Visa': 'View',
    'Hjälp': 'Help',
    'Avsluta': 'Quit',
    'Anpassa flikar': 'Customize tabs',
    'Textstorlek': 'Text size',
    'Mindre': 'Smaller',
    'Standard': 'Default',
    'Större': 'Larger',
    'Extra stor': 'Extra large',
    'Mörkt tema': 'Dark theme',
    'Enkelt läge – vanliga verktyg': 'Simple mode – common tools',
    'Stäng/minimera till systemfältet': 'Close/minimize to system tray',
    'Minimera till systemfältet': 'Minimize to system tray',
    'Avsluta MediaForge': 'Quit MediaForge',
    'Öppna MediaForge': 'Open MediaForge',
    'Hjälp och support': 'Help & support',
    'Support för MediaForge': 'MediaForge support',
    'Snabbhjälp': 'Quick help',
    'Kom igång': 'Getting started',
    'Krav och verktyg': 'Requirements and tools',
    'Loggar och integritet': 'Logs and privacy',
    'Kopiera diagnostik för support': 'Copy diagnostics for support',
    'GitHub-sidan kunde inte öppnas.': 'Could not open the GitHub page.',
    'MediaForge behöver systemets Python 3.10 eller senare. Appen installerar inte en egen Python-runtime.': 'MediaForge needs system Python 3.10 or later. The app does not install its own Python runtime.',
    'Video, bildspel och ljudverktyg behöver FFmpeg. Bred metadatahantering fungerar bäst med ExifTool.': 'Video, slideshow, and audio tools require FFmpeg. ExifTool is recommended for broad metadata support.',
    'Fellogg finns under Logs/errors.log. Läs igenom loggarna innan du delar dem; de kan innehålla filvägar och annons-ID:n.': 'The error log is under Logs/errors.log. Review logs before sharing; they may contain file paths and ad IDs.',
    'Diagnostik innehåller bara versions- och miljöinformation, inte dina filer eller logginnehåll.': 'Diagnostics contain only version and environment information, not your files or log contents.',
    'Kopiera diagnostik': 'Copy diagnostics',
    'Öppna GitHub-support': 'Open GitHub support',
    'Stäng': 'Close',
    'Diagnostik kopierad till urklipp.': 'Diagnostics copied to clipboard.',
    'Visa alla flikar': 'Show all tabs',
    'Fliken visas inte i valt arbetsläge.': 'This tab is outside the selected workspace mode.',
    'Inga flikar visas. Öppna menyn Flikar och markera de flikar du vill använda.': 'No tabs are shown. Open the Tabs menu and check the tabs you want to use.',
    'Dölj alla flikar': 'Hide all tabs',
    'Markera för att visa fliken; avmarkera för att dölja den.': 'Check to show this tab; uncheck to hide it.',
    'Appversion': 'App version',
    'Operativsystem': 'Operating system',
    'Python': 'Python',
    'Qt': 'Qt',
    'FFmpeg': 'FFmpeg',
    'ExifTool': 'ExifTool',
    'Tillgänglig': 'Available',
    'Saknas': 'Missing',
    'Minst en flik måste vara synlig i valt arbetsläge.': 'At least one tab must stay visible in the selected mode.'
})

def _configured_tool_folder(setting_key):
    try:
        settings = QtCore.QSettings(str(SETTINGS_FILE), QtCore.QSettings.Format.IniFormat)
        value = settings.value(setting_key, '')
        return str(value).strip() if value else ''
    except Exception:
        return ''


def _tool_in_folder(folder, names):
    if not folder:
        return None
    suffix = '.exe' if sys.platform == 'win32' else ''
    base = Path(folder).expanduser()
    for name in names:
        candidate = base / (name + suffix)
        if candidate.is_file():
            return str(candidate)
    return None


def find_ffmpeg():
    return _tool_in_folder(_configured_tool_folder('ffmpegFolder'), ('ffmpeg',)) or shutil.which('ffmpeg')


def find_ffprobe():
    return _tool_in_folder(_configured_tool_folder('ffmpegFolder'), ('ffprobe',)) or shutil.which('ffprobe')


def find_exiftool():
    return _tool_in_folder(_configured_tool_folder('exiftoolFolder'), ('exiftool',)) or shutil.which('exiftool')


def find_iso_tool():
    names = ('xorriso', 'genisoimage', 'mkisofs')
    return _tool_in_folder(_configured_tool_folder('isoToolFolder'), names) or next((shutil.which(name) for name in names if shutil.which(name)), None)


def exiftool(args, timeout=60):
    exe = find_exiftool()
    if not exe:
        raise RuntimeError('ExifTool saknas. Installera ExifTool för metadata i video, HEIC, PNG m.fl.')
    result = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or 'ExifTool misslyckades')
    return result.stdout.strip()


def file_date(path):
    try:
        value = exiftool(['-s3', '-DateTimeOriginal', '-CreateDate', '-d', '%Y:%m:%d %H:%M:%S', '--', str(path)], 20)
        for line in value.splitlines():
            try:
                return datetime.strptime(line.strip(), '%Y:%m:%d %H:%M:%S')
            except ValueError:
                pass
    except RuntimeError:
        pass
    return datetime.fromtimestamp(path.stat().st_mtime)


def set_dates(path, dt, write_meta, strip_software, remove_all=False):
    if not write_meta and not strip_software and not remove_all:
        return
    if find_exiftool():
        args = ['-overwrite_original', '-P']
        if remove_all:
            args.append('-all=')
        if write_meta:
            ds = dt.strftime('%Y:%m:%d %H:%M:%S')
            if path.suffix.lower() in VIDEO:
                args += [f'-QuickTime:CreateDate={ds}', f'-QuickTime:ModifyDate={ds}', f'-TrackCreateDate={ds}', f'-TrackModifyDate={ds}', f'-MediaCreateDate={ds}', f'-MediaModifyDate={ds}']
            else:
                args += [f'-AllDates={ds}']
        if strip_software and not remove_all:
            args += SOFTWARE_TAGS
        exiftool([*args, '--', str(path)])
    elif path.suffix.lower() in {'.jpg', '.jpeg', '.tif', '.tiff'}:
        try:
            import piexif
        except ImportError as exc:
            raise RuntimeError('Installera piexif eller ExifTool för JPEG/TIFF-metadata') from exc
        if remove_all and not write_meta:
            piexif.remove(str(path))
            return
        data = piexif.load(str(path)) if not remove_all else {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "Interop": {}, "thumbnail": None}
        if write_meta:
            ds = dt.strftime('%Y:%m:%d %H:%M:%S').encode('ascii')
            data['Exif'][piexif.ExifIFD.DateTimeOriginal] = ds
            data['Exif'][piexif.ExifIFD.DateTimeDigitized] = ds
            data['0th'][piexif.ImageIFD.DateTime] = ds
        if strip_software:
            data['0th'].pop(piexif.ImageIFD.Software, None)
            data['0th'].pop(0x000B, None)
        piexif.insert(piexif.dump(data), str(path))
    else:
        raise RuntimeError('ExifTool krävs för metadata i detta format')


def set_fs_date(path, dt):
    ts = dt.timestamp()
    os.utime(path, (ts, ts))
    if sys.platform == 'win32':
        # ExifTool kan sätta även Windows skapandedatum.
        if find_exiftool():
            exiftool(['-overwrite_original', f'-FileCreateDate={dt.strftime("%Y:%m:%d %H:%M:%S")}', '--', str(path)])
            os.utime(path, (ts, ts))
    elif sys.platform == 'darwin' and shutil.which('SetFile'):
        subprocess.run(['SetFile', '-d', dt.strftime('%m/%d/%Y %H:%M:%S'), str(path)], check=True, timeout=20)


def folder_pipeline_relative_path(source, root, preserve_structure, pipeline):
    source, root = Path(source), Path(root)
    relative = source.relative_to(root) if preserve_structure else Path(source.name)
    if pipeline == 'media_type':
        category = 'Videos' if source.suffix.lower() in VIDEO else 'Images'
        relative = Path(category) / relative
    return relative


def enhance(source, target, factor, sharp, color, clarity, keep_exif, quality=95, watermark=False, watermark_text='', watermark_position=0, watermark_opacity=55):
    with Image.open(source) as original:
        image = ImageOps.exif_transpose(original)
        w, h = image.size
        if w * h * factor * factor > 180_000_000:
            raise ValueError('Den färdiga bilden blir större än 180 megapixlar')
        exif = image.getexif() if keep_exif else None
        if exif:
            exif[274] = 1  # Pixels were already rotated by exif_transpose.
        has_transparency = 'A' in image.getbands() or image.info.get('transparency') is not None
        alpha = image.convert('RGBA').getchannel('A') if has_transparency else None
        rgb = image.convert('RGB')
        if alpha is not None and target.suffix.lower() in {'.jpg', '.jpeg'}:
            white_background = Image.new('RGB', image.size, (255, 255, 255))
            white_background.paste(rgb, mask=alpha)
            rgb = white_background
        if clarity:
            # Gentle autocontrast: a high cutoff washes out shadows and adds
            # haze, so keep it low and lean on contrast + sharpening instead.
            rgb = ImageOps.autocontrast(rgb, cutoff=min(.35, clarity / 250))
            rgb = ImageEnhance.Contrast(rgb).enhance(1 + clarity / 450)
        if color:
            rgb = ImageEnhance.Color(rgb).enhance(1 + color / 250)
        if factor != 1:
            rgb = rgb.resize((w * factor, h * factor), Image.Resampling.LANCZOS)
        if sharp:
            # Sharpen fine luminance detail without the broad halos and colour
            # fringes that multiple aggressive unsharp passes can produce.
            y, cb, cr = rgb.convert('YCbCr').split()
            y = y.filter(ImageFilter.UnsharpMask(radius=1.0, percent=int(sharp * 3), threshold=2))
            rgb = Image.merge('YCbCr', (y, cb, cr)).convert('RGB')
        if watermark and watermark_text.strip():
            from PIL import ImageDraw, ImageFont
            overlay = Image.new('RGBA', rgb.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            font_size = max(12, min(rgb.size) // 28)
            try:
                font = ImageFont.truetype('DejaVuSans.ttf', font_size)
            except Exception:
                font = ImageFont.load_default()
            text = watermark_text.strip()
            bbox = draw.textbbox((0, 0), text, font=font)
            text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            margin = max(10, min(rgb.size) // 40)
            positions = {
                0: (rgb.size[0] - text_w - margin, rgb.size[1] - text_h - margin),
                1: (margin, rgb.size[1] - text_h - margin),
                2: (rgb.size[0] - text_w - margin, margin),
                3: (margin, margin),
                4: ((rgb.size[0] - text_w) // 2, (rgb.size[1] - text_h) // 2),
            }
            x, y = positions.get(watermark_position, positions[0])
            alpha_value = int(255 * max(0, min(100, watermark_opacity)) / 100)
            draw.text((x - bbox[0], y - bbox[1]), text, font=font, fill=(255, 255, 255, alpha_value))
            rgb = Image.alpha_composite(rgb.convert('RGBA'), overlay).convert('RGB')
        if alpha is not None and target.suffix.lower() not in {'.jpg', '.jpeg'}:
            rgb.putalpha(alpha.resize(rgb.size, Image.Resampling.LANCZOS))
        kwargs = {}
        if target.suffix.lower() in {'.jpg', '.jpeg'}:
            kwargs.update(quality=max(1, min(100, int(quality))), subsampling=0, optimize=True)
        elif target.suffix.lower() == '.webp':
            kwargs.update(quality=max(1, min(100, int(quality))), method=6)
        elif target.suffix.lower() == '.png':
            kwargs.update(optimize=True)
        elif target.suffix.lower() in {'.tif', '.tiff'}:
            kwargs.update(compression='tiff_lzw')
        if exif and target.suffix.lower() in {'.jpg', '.jpeg', '.webp', '.png'}:
            kwargs['exif'] = exif.tobytes()
        rgb.save(target, **kwargs)


class Worker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, items, settings):
        super().__init__()
        self.items, self.settings = items, settings
        self.cancelled = False

    def run(self):
        s = self.settings
        root, archive = Path(s['root']), Path(s['archive'])
        output_mode = s.get('output_mode', 'archive')
        for i, source in enumerate(self.items, 1):
            if self.cancelled:
                self.message.emit('Avbrutet.')
                break
            temporary_target = None
            original_signature = None
            try:
                pipeline = s.get('folder_pipeline', 'standard') if output_mode == 'archive' else 'standard'
                relative = folder_pipeline_relative_path(source, root, s['structure'], pipeline)
                if output_mode == 'same_folder':
                    target = source.with_name(f'{source.stem}_rensad{source.suffix}')
                elif output_mode == 'overwrite':
                    target = source
                else:
                    target = archive / relative
                if output_mode != 'overwrite' and target.exists() and not s['overwrite']:
                    self.message.emit(f'HOPPADES ÖVER: {target.name} finns redan')
                    continue
                # Offset must be calculated before altering metadata or filesystem timestamps.
                dt = file_date(source) + s['delta'] if s['offset'] else s['date']
                target.parent.mkdir(parents=True, exist_ok=True)
                if output_mode in {'same_folder', 'overwrite'}:
                    if output_mode == 'overwrite':
                        stat = source.stat()
                        original_signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                    fd, temporary_name = tempfile.mkstemp(prefix=f'.{source.stem}.mediaforge-', suffix=source.suffix, dir=source.parent)
                    os.close(fd)
                    temporary_target = Path(temporary_name)
                    shutil.copy2(source, temporary_target)
                    working_target = temporary_target
                else:
                    working_target = target
                    if s['enhance'] and source.suffix.lower() in PHOTO:
                        if target.suffix.lower() not in {'.png', '.jpg', '.webp'}:
                            target = target.with_suffix('.png')
                            working_target = target
                        if target.exists() and not s['overwrite']:
                            self.message.emit(f'HOPPADES ÖVER: {target.name} finns redan')
                            continue
                        enhance(source, target, s['factor'], s['sharp'], s['color'], s['clarity'], s['keep_exif'], watermark=s.get('watermark', False), watermark_text=s.get('watermark_text', ''), watermark_position=s.get('watermark_position', 0), watermark_opacity=s.get('watermark_opacity', 55))
                    else:
                        shutil.copy2(source, target)
                errors = []
                try:
                    set_dates(working_target, dt, s['metadata'], s['strip'], s['remove_all'])
                except Exception as exc:
                    errors.append(f'metadata: {exc}')
                if s['filesystem']:
                    try:
                        set_fs_date(working_target, dt)
                    except Exception as exc:
                        errors.append(f'filsystem: {exc}')
                if output_mode in {'same_folder', 'overwrite'}:
                    if errors:
                        self.message.emit(f'FEL: {source.name}: originalet lämnades orört; ' + '; '.join(errors))
                        continue
                    if output_mode == 'overwrite':
                        current = source.stat()
                        signature = (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
                        if signature != original_signature:
                            raise RuntimeError('Originalet ändrades under bearbetningen och skrevs därför inte över.')
                    os.replace(working_target, target)
                    temporary_target = None
                    if output_mode == 'overwrite':
                        self.message.emit(f'KLAR: {relative} → {relative} (originalet ersatt)')
                    else:
                        self.message.emit(f'KLAR: {relative} → {target}')
                else:
                    self.message.emit(f'{"DELVIS" if errors else "KLAR"}: {relative} → {target}\n  ' + '; '.join(errors) if errors else f'KLAR: {relative} → {target}')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            finally:
                if temporary_target is not None:
                    try:
                        temporary_target.unlink(missing_ok=True)
                    except OSError:
                        LOGGER.warning('Kunde inte ta bort tillfällig fil %s', temporary_target)
                self.progress.emit(i, len(self.items))
        self.completed.emit()


class ProgressBar(QtWidgets.QProgressBar):
    """Progress indicator that consistently shows percentage and item counts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFormat('%p% (%v/%m)')


class DropEdit(QtWidgets.QLineEdit):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            path = Path(urls[0].toLocalFile())
            self.setText(str(path if path.is_dir() else path.parent))
            event.acceptProposedAction()



def register_modern_formats():
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
        try:
            from pillow_heif import register_avif_opener
            register_avif_opener()
        except (ImportError, AttributeError):
            pass  # Some releases register AVIF through the HEIF opener.
        return True
    except ImportError:
        return False


def image_file_to_qimage(path, maximum_size=None):
    """Load a common raster/vector image into an owned QImage, respecting EXIF rotation."""
    path = Path(path)
    if path.suffix.lower() == '.svg':
        try:
            from PyQt6.QtSvg import QSvgRenderer
        except ImportError as exc:
            raise RuntimeError('SVG-preview support from QtSvg is unavailable in this Python installation.') from exc
        renderer = QSvgRenderer(str(path))
        if not renderer.isValid():
            raise ValueError('The SVG file is invalid or could not be rendered.')
        size = renderer.defaultSize()
        if not size.isValid() or size.isEmpty():
            view_box = renderer.viewBoxF()
            width, height = max(1, int(view_box.width())), max(1, int(view_box.height()))
        else:
            width, height = size.width(), size.height()
        dimensions = (width, height)
        scale = 1.0
        if maximum_size and width > 0 and height > 0:
            scale = min(1.0, maximum_size[0] / width, maximum_size[1] / height)
        if width > 0 and height > 0 and width * height * scale * scale > 30_000_000:
            scale = min(scale, (30_000_000 / (width * height)) ** 0.5)
        output_width = max(1, min(12000, round(width * scale)))
        output_height = max(1, min(12000, round(height * scale)))
        qimage = QtGui.QImage(output_width, output_height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        qimage.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(qimage)
        renderer.render(painter, QtCore.QRectF(0, 0, output_width, output_height))
        painter.end()
        return qimage, dimensions
    with Image.open(path) as source:
        orientation = source.getexif().get(274, 1)
        dimensions = source.size[::-1] if orientation in (5, 6, 7, 8) else source.size
        # JPEG decoders can downsample while decoding, avoiding a full-size
        # image allocation. Preserve original oriented dimensions for metadata.
        if maximum_size and source.format == 'JPEG':
            draft_size = maximum_size[::-1] if orientation in (5, 6, 7, 8) else maximum_size
            source.draft('RGB', draft_size)
        image = ImageOps.exif_transpose(source)
        if maximum_size:
            image.thumbnail(maximum_size, Image.Resampling.LANCZOS, reducing_gap=3.0)
        has_alpha = 'A' in image.getbands() or image.info.get('transparency') is not None
        if has_alpha:
            image = image.convert('RGBA')
            pixel_format = QtGui.QImage.Format.Format_RGBA8888
            stride = image.width * 4
        else:
            image = image.convert('RGB')
            pixel_format = QtGui.QImage.Format.Format_RGB888
            stride = image.width * 3
        qimage = QtGui.QImage(image.tobytes(), image.width, image.height, stride, pixel_format).copy()
        return qimage, dimensions


class ImageLibraryScanWorker(QtCore.QThread):
    scan_completed = QtCore.pyqtSignal(object, bool)
    message = QtCore.pyqtSignal(str)

    IMAGE_EXTENSIONS = VIEWER_IMAGE_EXTENSIONS
    MODERN_EXTENSIONS = {'.heic', '.heif', '.avif'}
    SKIP_DIRS = {'.git', '.venv', '__pycache__', 'node_modules', 'MediaForge_Data'}

    def __init__(self, source, recursive=True, modern_formats=True):
        super().__init__()
        self.source = Path(source)
        self.recursive = recursive
        self.modern_formats = modern_formats
        self.cancelled = False

    def run(self):
        files = []
        extensions = self.IMAGE_EXTENSIONS if self.modern_formats else self.IMAGE_EXTENSIONS - self.MODERN_EXTENSIONS
        try:
            if self.recursive:
                for current, directories, names in os.walk(self.source):
                    if self.cancelled:
                        self.scan_completed.emit([], True)
                        return
                    directories[:] = sorted(name for name in directories if name not in self.SKIP_DIRS)
                    files.extend(Path(current) / name for name in names if Path(name).suffix.lower() in extensions)
            else:
                files = [path for path in self.source.iterdir() if path.is_file() and path.suffix.lower() in extensions]
        except OSError as exc:
            self.message.emit(f'Kunde inte läsa mappen: {exc}')
            self.scan_completed.emit([], False)
            return
        files.sort(key=lambda path: (path.name.casefold(), str(path.parent).casefold()))
        self.scan_completed.emit(files, self.cancelled)


class ReleaseUpdateWorker(QtCore.QThread):
    result_ready = QtCore.pyqtSignal(object)

    def __init__(self, apply_update=False):
        super().__init__()
        self.apply_update = apply_update
        self.cancelled = False
        self.process = None
        self.git_executable = None

    def cancel(self):
        self.cancelled = True
        process = self.process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def git(self, *args, allow_failure=False, timeout=45):
        if self.cancelled:
            raise InterruptedError('Update check was cancelled.')
        executable = self.git_executable or ('git.exe' if os.name == 'nt' else 'git')
        try:
            process = subprocess.Popen(
                [executable, '-C', str(APP_DIR), *args], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
            )
        except FileNotFoundError as exc:
            raise RuntimeError(f'Git executable could not be started ({executable}). Install Git or add git.exe to PATH.') from exc
        self.process = process
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if self.cancelled or time.monotonic() >= deadline:
                was_cancelled = self.cancelled
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                stdout, stderr = process.communicate()
                self.process = None
                if was_cancelled:
                    raise InterruptedError('Update check was cancelled.')
                raise TimeoutError(f'git {args[0]} timed out: {stderr.strip()}')
            time.sleep(0.1)
        stdout, stderr = process.communicate()
        self.process = None
        result = subprocess.CompletedProcess(process.args, process.returncode, stdout.strip(), stderr.strip())
        if result.returncode and not allow_failure:
            raise RuntimeError(result.stderr or result.stdout or f'git {args[0]} failed')
        return result

    def check_worktree(self):
        root = Path(self.git('rev-parse', '--show-toplevel').stdout).resolve()
        if root != APP_DIR.resolve():
            return None, 'wrong_repository'
        origin = self.git('remote', 'get-url', 'origin').stdout.rstrip('/').removesuffix('.git')
        expected = UPDATE_REMOTE_URL.removesuffix('.git')
        if origin not in {expected, 'git@github.com:Tokke2/MediaConverterPro'}:
            return None, 'wrong_repository'
        if self.git('status', '--porcelain', '--untracked-files=all').stdout:
            return None, 'dirty_worktree'
        return self.git('rev-parse', 'HEAD').stdout, None

    def latest_release_tag(self):
        request = urllib.request.Request(
            UPDATE_RELEASE_API,
            headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'MediaForge'},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response)
        tag = release.get('tag_name')
        if not isinstance(tag, str) or not tag.strip():
            raise RuntimeError('GitHub returned a release without a tag name.')
        tag = tag.strip()
        if len(tag) > 200 or any(not character.isprintable() for character in tag):
            raise RuntimeError('GitHub returned an invalid release tag.')
        return tag

    @staticmethod
    def manifest_fingerprint(files):
        digest = hashlib.sha256()
        for name in sorted(files):
            encoded_name = name.encode('utf-8')
            data = files[name]
            digest.update(len(encoded_name).to_bytes(4, 'big'))
            digest.update(encoded_name)
            digest.update(len(data).to_bytes(8, 'big'))
            digest.update(data)
        return digest.hexdigest()

    def git_bytes(self, *args, timeout=45):
        if self.cancelled:
            raise InterruptedError('Update check was cancelled.')
        executable = self.git_executable or ('git.exe' if os.name == 'nt' else 'git')
        try:
            process = subprocess.run(
                [executable, '-C', str(APP_DIR), *args],
                capture_output=True, timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(f'Git executable could not be started ({executable}). Install Git or add git.exe to PATH.') from exc
        if process.returncode:
            raise RuntimeError(process.stderr.decode('utf-8', 'replace').strip() or f'git {args[0]} failed')
        return process.stdout

    def local_release_files(self):
        files = {}
        for name in UPDATEABLE_RELEASE_FILES:
            path = APP_DIR / name
            if path.is_file() and not path.is_symlink():
                files[name] = path.read_bytes()
        return files

    def release_files_at(self, ref):
        files = {}
        for name in sorted(UPDATEABLE_RELEASE_FILES):
            try:
                files[name] = self.git_bytes('show', f'{ref}:{name}')
            except RuntimeError:
                pass  # The file does not exist at this ref.
        return files

    def download_release_files(self, tag):
        archive_url = 'https://codeload.github.com/Tokke2/MediaConverterPro/zip/refs/tags/' + quote(tag, safe='')
        request = urllib.request.Request(archive_url, headers={'User-Agent': 'MediaForge'})
        with urllib.request.urlopen(request, timeout=60) as response:
            archive_data = response.read(MAX_RELEASE_ARCHIVE_BYTES + 1)
        if len(archive_data) > MAX_RELEASE_ARCHIVE_BYTES:
            raise RuntimeError('The GitHub release source archive is too large to install safely.')

        files = {}
        modes = {}
        total_size = 0
        try:
            with zipfile.ZipFile(io.BytesIO(archive_data)) as archive:
                roots = set()
                for info in archive.infolist():
                    path = PurePosixPath(info.filename)
                    if path.is_absolute() or '..' in path.parts or chr(92) in info.filename:
                        raise RuntimeError('The GitHub release archive contains an unsafe path.')
                    if path.parts:
                        roots.add(path.parts[0])
                    if len(path.parts) != 2 or path.parts[1] not in UPDATEABLE_RELEASE_FILES or info.is_dir():
                        continue
                    name = path.parts[1]
                    if name in files:
                        raise RuntimeError(f'The GitHub release archive contains duplicate file: {name}')
                    mode = (info.external_attr >> 16) & 0xFFFF
                    if stat.S_ISLNK(mode):
                        raise RuntimeError(f'The GitHub release archive contains a symbolic link: {name}')
                    if info.file_size > MAX_RELEASE_FILE_BYTES:
                        raise RuntimeError(f'The GitHub release file is too large: {name}')
                    total_size += info.file_size
                    if total_size > MAX_RELEASE_FILES_BYTES:
                        raise RuntimeError('The GitHub release files are too large to install safely.')
                    data = archive.read(info)
                    if len(data) != info.file_size:
                        raise RuntimeError(f'The GitHub release file is incomplete: {name}')
                    files[name] = data
                    modes[name] = stat.S_IMODE(mode) if mode else None
                if len(roots) != 1:
                    raise RuntimeError('The GitHub release source archive has an unexpected folder structure.')
        except zipfile.BadZipFile as exc:
            raise RuntimeError('GitHub did not return a valid source ZIP archive.') from exc
        if 'fotoverktyg.pyw' not in files:
            raise RuntimeError('The GitHub release archive does not contain the MediaForge application.')
        return files, modes

    def install_release_files(self, tag, files, modes):
        temp_root = APP_DATA_DIR / 'Temp'
        temp_root.mkdir(parents=True, exist_ok=True)
        backup_root = APP_DATA_DIR / 'Backups' / 'ReleaseUpdate' / f'{time.strftime("%Y%m%d-%H%M%S")}-{time.time_ns()}-{os.getpid()}'
        for name in files:
            if (APP_DIR / name).is_symlink():
                raise RuntimeError(f'Refusing to replace a symbolic link: {name}')
        changed = [name for name, data in files.items()
                   if not (APP_DIR / name).is_file() or (APP_DIR / name).read_bytes() != data]
        if not changed:
            return

        backups_created = []
        replaced = []
        with tempfile.TemporaryDirectory(prefix='release-update-', dir=temp_root) as staging_name:
            staging = Path(staging_name)
            for name in changed:
                destination = APP_DIR / name
                if destination.is_symlink():
                    raise RuntimeError(f'Refusing to replace a symbolic link: {name}')
                staged_file = staging / name
                staged_file.write_bytes(files[name])
                mode = modes.get(name)
                if mode is None:
                    mode = stat.S_IMODE(destination.stat().st_mode) if destination.exists() else 0o644
                os.chmod(staged_file, mode)
                if destination.exists():
                    backup = backup_root / name
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, backup)
                    backups_created.append((name, backup))
            try:
                for name in changed:
                    os.replace(staging / name, APP_DIR / name)
                    replaced.append(name)
                for name in changed:
                    if (APP_DIR / name).read_bytes() != files[name]:
                        raise IOError(f'Installed file verification failed: {name}')
            except Exception:
                backup_by_name = dict(backups_created)
                for name in reversed(replaced):
                    backup = backup_by_name.get(name)
                    destination = APP_DIR / name
                    if backup is not None and backup.exists():
                        os.replace(backup, destination)
                    elif destination.exists():
                        destination.unlink()
                raise
        # Only the backup for this update is removed, after verification.
        try:
            if backup_root.exists():
                shutil.rmtree(backup_root)
        except OSError:
            LOGGER.warning('Could not remove completed update backup: %s', backup_root, exc_info=True)
        LOGGER.info('Release %s files installed and verified: %s', tag, ', '.join(changed))

    def run_archive_update(self, tag):
        files, modes = self.download_release_files(tag)
        local_files = self.local_release_files()
        local = self.manifest_fingerprint(local_files)
        remote = self.manifest_fingerprint(files)
        changed_files = sorted(name for name in files
                               if name not in local_files or local_files[name] != files[name])
        if not changed_files:
            self.result_ready.emit({'status': 'current', 'local': local, 'remote': remote, 'tag': tag, 'method': 'archive'})
            return
        if not self.apply_update:
            self.result_ready.emit({'status': 'available', 'local': local, 'remote': remote, 'tag': tag,
                                    'changed_files': changed_files, 'method': 'archive'})
            return
        self.install_release_files(tag, files, modes)
        self.result_ready.emit({'status': 'updated', 'local': local, 'remote': remote, 'tag': tag,
                                'changed_files': changed_files, 'method': 'archive'})

    def run(self):
        try:
            if not (APP_DIR / '.git').exists():
                tag = self.latest_release_tag()
                self.run_archive_update(tag)
                return
            git_command = 'git.exe' if os.name == 'nt' else 'git'
            self.git_executable = shutil.which(git_command)
            if not self.git_executable:
                self.result_ready.emit({'status': 'skipped', 'reason': 'git_unavailable'})
                return
            local, reason = self.check_worktree()
            if reason:
                self.result_ready.emit({'status': 'skipped', 'reason': reason})
                return
            branch = self.git('symbolic-ref', '--short', 'HEAD', allow_failure=True)
            if branch.returncode or branch.stdout in {'main', 'master'}:
                self.result_ready.emit({'status': 'skipped', 'reason': 'protected_branch'})
                return
            tag = self.latest_release_tag()
            if self.git('check-ref-format', f'refs/tags/{tag}', allow_failure=True).returncode:
                raise RuntimeError(f'GitHub returned an invalid release tag: {tag}')
            self.git('fetch', '--quiet', '--no-tags', UPDATE_REMOTE_URL, f'refs/tags/{tag}', timeout=90)
            local_after_fetch, reason = self.check_worktree()
            if reason:
                self.result_ready.emit({'status': 'skipped', 'reason': reason, 'tag': tag})
                return
            local = local_after_fetch
            remote = self.git('rev-parse', 'FETCH_HEAD').stdout
            if local == remote:
                self.result_ready.emit({'status': 'current', 'local': local, 'remote': remote, 'tag': tag})
                return
            # Compare the updateable app files themselves (SHA-256), not just
            # commit IDs: this catches manually changed files and avoids
            # offering an update when only non-app files differ.
            local_files = self.local_release_files()
            remote_files = self.release_files_at('FETCH_HEAD')
            changed_files = sorted(
                name for name in set(local_files) | set(remote_files)
                if local_files.get(name) != remote_files.get(name)
            )
            if not changed_files:
                self.result_ready.emit({'status': 'current', 'local': local, 'remote': remote, 'tag': tag})
                return
            release_is_ancestor = self.git('merge-base', '--is-ancestor', 'FETCH_HEAD', 'HEAD', allow_failure=True)
            if release_is_ancestor.returncode == 0:
                self.result_ready.emit({'status': 'current', 'local': local, 'remote': remote, 'tag': tag, 'local_ahead': True})
                return
            local_is_ancestor = self.git('merge-base', '--is-ancestor', 'HEAD', 'FETCH_HEAD', allow_failure=True)
            if local_is_ancestor.returncode == 0:
                if not self.apply_update:
                    self.result_ready.emit({'status': 'available', 'local': local, 'remote': remote, 'tag': tag,
                                            'changed_files': changed_files, 'method': 'git-fast-forward'})
                    return
                # Never merge or leave the current branch. Require the release
                # commit to be contained in its identically named origin branch.
                branch_ref = 'refs/heads/' + branch.stdout
                self.git('fetch', '--quiet', '--no-tags', UPDATE_REMOTE_URL, branch_ref, timeout=90)
                if self.git('merge-base', '--is-ancestor', remote, 'FETCH_HEAD', allow_failure=True).returncode:
                    self.result_ready.emit({'status': 'skipped', 'reason': 'not_fast_forward', 'tag': tag})
                    return
                latest_local, reason = self.check_worktree()
                if reason or latest_local != local or self.git('symbolic-ref', '--short', 'HEAD', allow_failure=True).stdout != branch.stdout:
                    self.result_ready.emit({'status': 'skipped', 'reason': reason or 'dirty_worktree', 'tag': tag})
                    return
                self.git('reset', '--keep', remote)
                self.result_ready.emit({'status': 'updated', 'local': local, 'remote': remote, 'tag': tag,
                                        'method': 'git-fast-forward'})
                return
            self.result_ready.emit({'status': 'skipped', 'reason': 'not_fast_forward', 'tag': tag})
        except InterruptedError:
            self.result_ready.emit({'status': 'cancelled'})
        except Exception as exc:
            self.result_ready.emit({'status': 'error', 'message': str(exc)})


class FitImageLabel(QtWidgets.QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.source_image = None
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(120, 100)

    def set_image(self, image):
        self.source_image = image
        self.refresh_image()

    def refresh_image(self):
        if self.source_image is None or self.source_image.isNull():
            self.setPixmap(QtGui.QPixmap())
            return
        # Render at physical-pixel resolution on high-DPI displays, while
        # reporting the pixmap size in Qt's logical pixels for the layout.
        dpr = self.devicePixelRatioF()
        size = self.contentsRect().size()
        physical_size = QtCore.QSize(max(1, round(size.width() * dpr)), max(1, round(size.height() * dpr)))
        pixmap = QtGui.QPixmap.fromImage(self.source_image).scaled(physical_size, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(dpr)
        self.setPixmap(pixmap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_image()


class FullScreenImageViewer(QtWidgets.QDialog):
    def __init__(self, paths, start_index, parent=None):
        super().__init__(parent)
        self.paths = list(paths)
        self.index = max(0, min(start_index, len(self.paths) - 1))
        self.setWindowTitle('MediaForge')
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet('QDialog { background: #080b12; } QLabel { color: white; background: #080b12; }')
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.image_label = FitImageLabel()
        self.image_label.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        layout.addWidget(self.image_label, 1)
        self.caption = QtWidgets.QLabel()
        self.caption.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.caption)
        self.show_current()
        self.showFullScreen()
        self.image_label.setFocus()

    def show_current(self):
        if not self.paths:
            return
        path = self.paths[self.index]
        try:
            screen = QtWidgets.QApplication.primaryScreen()
            available = screen.availableGeometry().size() if screen else QtCore.QSize(1600, 1000)
            qimage, _ = image_file_to_qimage(path, (available.width() * 2, available.height() * 2))
            self.image_label.set_image(qimage)
            caption = 'Bild {current} av {total} · {name} · ←/→ · Esc'
            translator = getattr(self.parent(), 'translated', lambda text: text)
            self.caption.setText(translator(caption).format(current=self.index + 1, total=len(self.paths), name=path.name))
        except Exception as exc:
            self.image_label.setText(str(exc))

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
        elif event.key() in (QtCore.Qt.Key.Key_Right, QtCore.Qt.Key.Key_PageDown):
            self.index = min(len(self.paths) - 1, self.index + 1)
            self.show_current()
        elif event.key() in (QtCore.Qt.Key.Key_Left, QtCore.Qt.Key.Key_PageUp):
            self.index = max(0, self.index - 1)
            self.show_current()
        else:
            super().keyPressEvent(event)


class ImageOptimizeWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    FORMATS = {'.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.bmp', '.heic', '.heif', '.avif'}

    def __init__(self, source, destination, recursive, clear_metadata):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.clear_metadata = clear_metadata
        self.cancelled = False

    def run(self):
        if any(p.suffix.lower() in {'.heic', '.heif', '.avif'} for p in self.source.rglob('*') if p.is_file()) and not register_modern_formats():
            self.message.emit('INFO: HEIC/AVIF kräver pillow-heif. Övriga bildformat fortsätter att bearbetas.')
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(p for p in candidates if p.is_file() and p.suffix.lower() in self.FORMATS)
        if not files:
            self.message.emit('Inga stödda bilder hittades (JPG, PNG, WEBP, TIFF, BMP, HEIC/HEIF, AVIF).')
            self.completed.emit()
            return
        for i, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('Bildoptimering avbruten.')
                break
            try:
                target = self.destination / source.relative_to(self.source)
                if target.exists():
                    target = target.with_name(f'{target.stem}_2{target.suffix}')
                    n = 3
                    while target.exists():
                        target = target.with_name(f'{source.stem}_{n}{source.suffix}')
                        n += 1
                target.parent.mkdir(parents=True, exist_ok=True)
                ext = source.suffix.lower()
                if ext in {'.jpg', '.jpeg'}:
                    # Keep the existing JPEG bitstream: re-encoding would reduce quality.
                    shutil.copy2(source, target)
                    if self.clear_metadata:
                        set_dates(target, datetime.now(), False, False, True)
                else:
                    with Image.open(source) as original:
                        image = ImageOps.exif_transpose(original)
                        kwargs = {}
                        if not self.clear_metadata:
                            exif = image.getexif()
                            if exif:
                                exif[274] = 1
                                kwargs['exif'] = exif.tobytes()
                            if original.info.get('icc_profile'):
                                kwargs['icc_profile'] = original.info['icc_profile']
                        if ext == '.png':
                            kwargs['optimize'] = True
                        elif ext == '.webp':
                            kwargs.update(lossless=True, method=6)
                        elif ext in {'.tif', '.tiff'}:
                            kwargs.update(compression='tiff_adobe_deflate')
                        # Re-saving PNG/TIFF is lossless; WEBP uses its lossless encoder.
                        image.save(target, **kwargs)
                    if self.clear_metadata and ext in {'.bmp'}:
                        self.message.emit(f'INFO: metadata-rensning stöds inte i BMP: {source.name}')
                size_in = source.stat().st_size
                size_out = target.stat().st_size
                delta = (1 - size_out / size_in) * 100 if size_in else 0
                label = f'{delta:+.1f}%'
                self.message.emit(f'KLAR: {source.relative_to(self.source)} → {target.name} ({size_in:,} → {size_out:,} byte; {label})')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            finally:
                self.progress.emit(i, len(files))
        self.completed.emit()


class VideoConvertWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, source, destination, recursive, crf, max_size):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.crf = crf
        self.max_size = max_size
        self.cancelled = False
        self.process = None

    def run(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.message.emit('FEL: FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.completed.emit()
            return
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(p for p in candidates if p.is_file() and p.suffix.lower() in VIDEO)
        if not files:
            self.message.emit('Inga videofiler hittades.')
            self.completed.emit()
            return
        for i, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('Videokonvertering avbruten.')
                break
            try:
                target = self.destination / source.relative_to(self.source).with_suffix('.mp4')
                if target.resolve() == source.resolve() or target.exists():
                    n = 2
                    candidate = target.with_name(f'{target.stem}_{n}{target.suffix}')
                    while candidate.exists():
                        n += 1
                        candidate = target.with_name(f'{target.stem}_{n}{target.suffix}')
                    target = candidate
                target.parent.mkdir(parents=True, exist_ok=True)
                args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0:v:0', '-map', '0:a?', '-c:v', 'libx264', '-preset', 'medium', '-crf', str(self.crf), '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart']
                if self.max_size:
                    args += ['-vf', f"scale=w='min({self.max_size[0]},iw)':h='min({self.max_size[1]},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"]
                args += ['-y', str(target)]
                self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                while self.process.poll() is None:
                    if self.cancelled:
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            self.process.kill()
                        break
                    self.msleep(200)
                code = self.process.wait()
                err = self.process.stderr.read()[-1800:] if self.process.stderr else ''
                self.process = None
                if self.cancelled:
                    if target.exists():
                        target.unlink()
                    self.message.emit('Videokonvertering avbruten.')
                    break
                if code:
                    if target.exists():
                        target.unlink()
                    raise RuntimeError(err.strip() or f'FFmpeg avslutades med kod {code}')
                self.message.emit(f'KLAR: {source.relative_to(self.source)} → {target} ({source.stat().st_size:,} → {target.stat().st_size:,} byte)')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            finally:
                self.progress.emit(i, len(files))
        self.completed.emit()

    def cancel(self):
        self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


class SlideshowWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, images, output, music, slide_seconds, transition, transition_seconds, size):
        super().__init__()
        self.images = [Path(path) for path in images]
        self.output = Path(output)
        self.music = Path(music) if music else None
        self.slide_seconds = float(slide_seconds)
        self.transition = transition
        self.transition_seconds = float(transition_seconds)
        self.size = tuple(size)
        self.cancelled = False
        self.process = None

    def cancel(self):
        self.cancelled = True
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                pass

    def run(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.message.emit('FEL: FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.completed.emit()
            return
        if not self.images:
            self.message.emit('FEL: Välj minst en bild till bildspelet.')
            self.completed.emit()
            return
        temporary_output = None
        try:
            register_modern_formats()
            self.output.parent.mkdir(parents=True, exist_ok=True)
            temporary_root = APP_DATA_DIR / 'Temp'
            temporary_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='slideshow-', dir=temporary_root) as work_dir:
                frames_dir = Path(work_dir)
                total = len(self.images)
                self.progress.emit(0, total)
                for index, source in enumerate(self.images, 1):
                    if self.cancelled:
                        raise InterruptedError('Bildspel avbrutet.')
                    with Image.open(source) as opened:
                        image = ImageOps.exif_transpose(opened)
                        rgba = image.convert('RGBA')
                        canvas = Image.new('RGB', rgba.size, (0, 0, 0))
                        canvas.paste(rgba, mask=rgba.getchannel('A'))
                        frame = ImageOps.contain(canvas, self.size, method=Image.Resampling.LANCZOS)
                        output_frame = Image.new('RGB', self.size, (0, 0, 0))
                        output_frame.paste(frame, ((self.size[0] - frame.width) // 2, (self.size[1] - frame.height) // 2))
                        output_frame.save(frames_dir / f'frame_{index:05d}.jpg', 'JPEG', quality=95, optimize=True)
                    self.progress.emit(index, total)
                if self.cancelled:
                    raise InterruptedError('Bildspel avbrutet.')

                fd, temporary_output = tempfile.mkstemp(prefix='.mediaforge-slideshow-', suffix='.mp4', dir=self.output.parent)
                os.close(fd)
                args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-filter_complex_threads', '1']
                frame_paths = [frames_dir / f'frame_{index:05d}.jpg' for index in range(1, total + 1)]
                for frame in frame_paths:
                    args += ['-loop', '1', '-framerate', '30', '-t', f'{self.slide_seconds:.3f}', '-i', str(frame)]
                if self.music:
                    args += ['-stream_loop', '-1', '-i', str(self.music)]

                filters = []
                for index in range(total):
                    filters.append(f'[{index}:v]fps=30,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{index}]')
                if total == 1:
                    filters.append('[v0]format=yuv420p[vout]')
                    video_seconds = self.slide_seconds
                elif self.transition == 'none':
                    filters.append(''.join(f'[v{index}]' for index in range(total)) + f'concat=n={total}:v=1:a=0[vout]')
                    video_seconds = total * self.slide_seconds
                else:
                    previous = 'v0'
                    overlap = min(self.transition_seconds, self.slide_seconds - 0.1)
                    for index in range(1, total):
                        current = f'x{index}'
                        offset = index * (self.slide_seconds - overlap)
                        filters.append(
                            f'[{previous}][v{index}]xfade=transition={self.transition}:'
                            f'duration={overlap:.3f}:offset={offset:.3f}[{current}]'
                        )
                        previous = current
                    filters.append(f'[{previous}]format=yuv420p[vout]')
                    video_seconds = total * self.slide_seconds - (total - 1) * overlap
                args += ['-filter_complex', ';'.join(filters), '-map', '[vout]']
                if self.music:
                    args += ['-map', f'{total}:a:0', '-c:a', 'aac', '-b:a', '192k', '-shortest']
                else:
                    args += ['-an']
                args += [
                    '-t', f'{video_seconds:.3f}', '-r', '30', '-c:v', 'libx264',
                    '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p',
                    '-movflags', '+faststart', '-y', temporary_output,
                ]
                self.message.emit('Bilderna är klara; FFmpeg skapar MP4-filen…')
                self.progress.emit(-1, 0)
                error_log = frames_dir / 'ffmpeg-error.log'
                with error_log.open('wb') as stderr_file:
                    self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=stderr_file)
                    while self.process.poll() is None:
                        if self.cancelled:
                            self.process.terminate()
                            try:
                                self.process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                self.process.kill()
                            break
                        self.msleep(100)
                    return_code = self.process.wait()
                self.process = None
                if self.cancelled:
                    raise InterruptedError('Bildspel avbrutet.')
                if return_code:
                    error = error_log.read_bytes()[-4000:].decode('utf-8', errors='replace').strip()
                    raise RuntimeError(error or f'FFmpeg avslutades med kod {return_code}.')
                os.replace(temporary_output, self.output)
                temporary_output = None
                self.progress.emit(1, 1)
                self.message.emit(f'KLAR: Bildspel sparat: {self.output}')
        except InterruptedError:
            self.message.emit('Bildspel avbrutet.')
        except Exception as exc:
            self.message.emit(f'FEL: Bildspel kunde inte skapas: {exc}')
        finally:
            self.process = None
            if temporary_output and os.path.exists(temporary_output):
                try:
                    os.unlink(temporary_output)
                except OSError:
                    pass
            self.completed.emit()


class VideoAudioWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, source, destination, recursive, action, audio_format='mp3'):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.action = action
        self.audio_format = audio_format.lower()
        self.cancelled = False
        self.process = None

    def run(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.message.emit('FEL: FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.completed.emit()
            return
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(path for path in candidates if path.is_file() and path.suffix.lower() in VIDEO)
        if not files:
            self.message.emit('Inga videofiler hittades.')
            self.completed.emit()
            return
        codecs = {'mp3': ['-c:a', 'libmp3lame', '-q:a', '2'], 'wav': ['-c:a', 'pcm_s16le'], 'flac': ['-c:a', 'flac']}
        for index, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('Ljud/videojobb avbrutet.')
                break
            target = None
            try:
                relative = source.relative_to(self.source)
                if self.action == 'extract':
                    target = self.destination / relative.with_suffix('.' + self.audio_format)
                    args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0:a:0', '-vn', '-map_metadata', '0', *codecs[self.audio_format]]
                else:
                    target = self.destination / relative.with_name(relative.stem + '_no_audio' + relative.suffix)
                    args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0', '-c', 'copy', '-an', '-map_metadata', '0', '-map_chapters', '0']
                target.parent.mkdir(parents=True, exist_ok=True)
                stem, suffix = target.stem, target.suffix
                number = 2
                while target.exists():
                    target = target.with_name(f'{stem}_{number}{suffix}')
                    number += 1
                args += ['-n', str(target)]
                self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                while self.process.poll() is None:
                    if self.cancelled:
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            self.process.kill()
                        break
                    self.msleep(200)
                code = self.process.wait()
                error = self.process.stderr.read()[-1800:] if self.process.stderr else ''
                self.process = None
                if self.cancelled:
                    if target.exists():
                        target.unlink()
                    self.message.emit('Ljud/videojobb avbrutet.')
                    break
                if code:
                    if target.exists():
                        target.unlink()
                    raise RuntimeError(error.strip() or f'FFmpeg avslutades med kod {code}')
                action_text = 'Ljudspår extraherat' if self.action == 'extract' else 'Ljudspår borttaget; video kopierad utan omkodning'
                self.message.emit(f'KLAR: {action_text}: {source.relative_to(self.source)} → {target}')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            finally:
                self.progress.emit(index, len(files))
        self.completed.emit()

    def cancel(self):
        self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


class ColorProfileWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, source, destination, recursive, assumed_source, target_profile):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.assumed_source = assumed_source
        self.target_profile = target_profile
        self.cancelled = False

    @staticmethod
    def qt_profile(name):
        enum_name = IMAGE_COLOR_PROFILES[name]
        named = getattr(QtGui.QColorSpace.NamedColorSpace, enum_name, None)
        if named is None:
            raise RuntimeError(f'This Qt version does not provide the {name} color space.')
        profile = QtGui.QColorSpace(named)
        if not profile.isValid():
            raise RuntimeError(f'Could not initialize the {name} color space.')
        return profile

    def run(self):
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(path for path in candidates if path.is_file() and path.suffix.lower() in PHOTO)
        if not files:
            self.message.emit('INFO: Inga stödda bilder hittades.')
            self.completed.emit()
            return
        try:
            assumed = self.qt_profile(self.assumed_source)
            target_space = self.qt_profile(self.target_profile)
        except Exception as exc:
            self.message.emit(f'FEL: {exc}')
            self.completed.emit()
            return
        for index, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('INFO: Färgprofilkonvertering avbruten.')
                break
            try:
                image = QtGui.QImage(str(source))
                if image.isNull():
                    raise RuntimeError('Qt could not decode this image format.')
                source_space = image.colorSpace()
                if not source_space.isValid():
                    image.setColorSpace(assumed)
                converted = image.convertedToColorSpace(target_space)
                if converted.isNull():
                    raise RuntimeError('Qt could not convert this image between the selected color spaces.')
                relative = source.relative_to(self.source)
                target = self.destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                stem, suffix = target.stem, target.suffix
                number = 2
                while target.exists():
                    target = target.with_name(f'{stem}_{number}{suffix}')
                    number += 1
                writer = QtGui.QImageWriter(str(target))
                if target.suffix.lower() in {'.jpg', '.jpeg'}:
                    writer.setQuality(95)
                if not writer.write(converted):
                    raise RuntimeError(writer.errorString() or 'Qt could not save this image format.')
                self.message.emit(f'KLAR: {source.relative_to(self.source)} → {target} ({self.assumed_source} → {self.target_profile})')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            self.progress.emit(index, len(files))
        self.completed.emit()

    def cancel(self):
        self.cancelled = True


class VideoStabilizeWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    def __init__(self, source, destination, recursive, radius):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.radius = int(radius)
        self.cancelled = False
        self.process = None

    def run(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.message.emit('FEL: FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.completed.emit()
            return
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(path for path in candidates if path.is_file() and path.suffix.lower() in VIDEO)
        if not files:
            self.message.emit('Inga videofiler hittades.')
            self.completed.emit()
            return
        for index, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('INFO: Videostabilisering avbruten.')
                break
            target = None
            try:
                relative = source.relative_to(self.source)
                target = self.destination / relative.with_name(relative.stem + '_stabilized.mp4')
                target.parent.mkdir(parents=True, exist_ok=True)
                stem, suffix = target.stem, target.suffix
                number = 2
                while target.exists():
                    target = target.with_name(f'{stem}_{number}{suffix}')
                    number += 1
                video_filter = f'deshake=rx={self.radius}:ry={self.radius}:edge=mirror'
                args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0:v:0', '-map', '0:a?', '-vf', video_filter, '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-map_metadata', '0', '-map_chapters', '0', '-movflags', '+faststart', '-n', str(target)]
                self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                while self.process.poll() is None:
                    if self.cancelled:
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            self.process.kill()
                        break
                    self.msleep(200)
                code = self.process.wait()
                error = self.process.stderr.read()[-1800:] if self.process.stderr else ''
                self.process = None
                if self.cancelled:
                    if target.exists():
                        target.unlink()
                    self.message.emit('INFO: Videostabilisering avbruten.')
                    break
                if code:
                    if target.exists():
                        target.unlink()
                    raise RuntimeError(error.strip() or f'FFmpeg avslutades med kod {code}')
                self.message.emit(f'KLAR: Stabiliserad kopia: {source.relative_to(self.source)} → {target}')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            self.progress.emit(index, len(files))
        self.completed.emit()

    def cancel(self):
        self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


class AudioCleanupWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()

    AUDIO_CODECS = {
        '.mp3': ['-c:a', 'libmp3lame', '-q:a', '2'],
        '.wav': ['-c:a', 'pcm_s16le'],
        '.flac': ['-c:a', 'flac'],
        '.m4a': ['-c:a', 'aac', '-b:a', '192k'],
        '.aac': ['-c:a', 'aac', '-b:a', '192k'],
        '.ogg': ['-c:a', 'libvorbis', '-q:a', '5'],
        '.opus': ['-c:a', 'libopus', '-b:a', '160k'],
        '.wma': ['-c:a', 'wmav2', '-b:a', '192k'],
        '.aiff': ['-c:a', 'pcm_s16be'],
        '.aif': ['-c:a', 'pcm_s16be'],
    }

    def __init__(self, source, destination, recursive, action):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.action = action
        self.cancelled = False
        self.process = None

    def run(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.message.emit('FEL: FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.completed.emit()
            return
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(path for path in candidates if path.is_file() and (path.suffix.lower() in VIDEO or path.suffix.lower() in AUDIO_FILE_EXTENSIONS))
        if not files:
            self.message.emit('INFO: Inga ljud- eller videofiler hittades.')
            self.completed.emit()
            return
        audio_filter = 'loudnorm=I=-16:TP=-1.5:LRA=11' if self.action == 'normalize' else 'afftdn=nf=-25'
        for index, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('INFO: Ljudbearbetning avbruten.')
                break
            target = None
            try:
                extension = source.suffix.lower()
                is_video = extension in VIDEO
                relative = source.relative_to(self.source)
                if is_video:
                    suffix = '_normalized' if self.action == 'normalize' else '_denoised'
                    target = self.destination / relative.with_name(relative.stem + suffix + '.mkv')
                    args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0:v?', '-map', '0:a', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-af', audio_filter, '-map_metadata', '0', '-map_chapters', '0']
                else:
                    target = self.destination / relative.with_name(relative.stem + ('_normalized' if self.action == 'normalize' else '_denoised') + extension)
                    args = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(source), '-map', '0:a:0', '-vn', '-af', audio_filter, *self.AUDIO_CODECS[extension], '-map_metadata', '0']
                target.parent.mkdir(parents=True, exist_ok=True)
                stem, suffix = target.stem, target.suffix
                number = 2
                while target.exists():
                    target = target.with_name(f'{stem}_{number}{suffix}')
                    number += 1
                args += ['-n', str(target)]
                self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                while self.process.poll() is None:
                    if self.cancelled:
                        self.process.terminate()
                        try:
                            self.process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            self.process.kill()
                        break
                    self.msleep(200)
                code = self.process.wait()
                error = self.process.stderr.read()[-1800:] if self.process.stderr else ''
                self.process = None
                if self.cancelled:
                    if target.exists():
                        target.unlink()
                    self.message.emit('INFO: Ljudbearbetning avbruten.')
                    break
                if code:
                    if target.exists():
                        target.unlink()
                    raise RuntimeError(error.strip() or f'FFmpeg avslutades med kod {code}')
                label = 'Normaliserad' if self.action == 'normalize' else 'Brusreducerad'
                self.message.emit(f'KLAR: {label}: {source.relative_to(self.source)} → {target}')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            self.progress.emit(index, len(files))
        self.completed.emit()

    def cancel(self):
        self.cancelled = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


class CodecReportWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    report_ready = QtCore.pyqtSignal(object)

    def __init__(self, source, recursive):
        super().__init__()
        self.source = Path(source)
        self.recursive = recursive
        self.cancelled = False

    @staticmethod
    def rate(value):
        try:
            fraction = Fraction(value)
            return f'{float(fraction):.4g} fps' if fraction.denominator != 1 else f'{fraction.numerator} fps'
        except (ValueError, ZeroDivisionError, TypeError):
            return ''

    @staticmethod
    def bitrate(value):
        try:
            number = int(value)
            return f'{number / 1_000_000:.2f} Mb/s' if number >= 1_000_000 else f'{number / 1000:.0f} kb/s'
        except (ValueError, TypeError):
            return ''

    def run(self):
        ffprobe = find_ffprobe()
        if not ffprobe:
            self.message.emit('FEL: ffprobe saknas. Installera FFmpeg/ffprobe, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…')
            self.report_ready.emit([])
            return
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        extensions = VIDEO | AUDIO_FILE_EXTENSIONS
        files = sorted(path for path in candidates if path.is_file() and path.suffix.lower() in extensions)
        if not files:
            self.message.emit('INFO: Inga mediafiler hittades i mappen.')
            self.report_ready.emit([])
            return
        rows = []
        for index, path in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('INFO: Codec-rapport avbruten.')
                self.report_ready.emit([])
                return
            row = {'Fil': str(path), 'Container': '', 'Längd': '', 'Video-codec': '', 'Upplösning': '', 'Bildfrekvens': '', 'Video-bitrate': '', 'Ljud-codec': '', 'Ljudformat': '', 'Ljud-bitrate': '', 'Fel': ''}
            try:
                result = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration,bit_rate:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,bit_rate,sample_rate,channels,channel_layout', '-of', 'json', str(path)], capture_output=True, text=True, timeout=120)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or f'ffprobe exited with code {result.returncode}')
                data = json.loads(result.stdout or '{}')
                fmt = data.get('format', {})
                try:
                    row['Container'] = fmt.get('format_name', '')
                    row['Längd'] = f"{float(fmt.get('duration', 0)):.2f} s"
                except (TypeError, ValueError):
                    row['Längd'] = ''
                streams = data.get('streams', [])
                video = next((stream for stream in streams if stream.get('codec_type') == 'video'), {})
                audio = next((stream for stream in streams if stream.get('codec_type') == 'audio'), {})
                row['Video-codec'] = video.get('codec_name', '')
                if video.get('width') and video.get('height'):
                    row['Upplösning'] = f"{video['width']}×{video['height']}"
                row['Bildfrekvens'] = self.rate(video.get('avg_frame_rate') or video.get('r_frame_rate'))
                row['Video-bitrate'] = self.bitrate(video.get('bit_rate'))
                row['Ljud-codec'] = audio.get('codec_name', '')
                if audio:
                    row['Ljudformat'] = f"{audio.get('sample_rate', '')} Hz, {audio.get('channels', '')} ch"
                row['Ljud-bitrate'] = self.bitrate(audio.get('bit_rate')) or (self.bitrate(fmt.get('bit_rate')) if not video else '')
            except Exception as exc:
                row['Fel'] = str(exc)
            rows.append(row)
            self.progress.emit(index, len(files))
        self.message.emit(f'INFO: Codec-rapport klar. {len(rows)} filer analyserades.')
        self.report_ready.emit(rows)

    def cancel(self):
        self.cancelled = True


class DuplicateScanWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    scan_completed = QtCore.pyqtSignal(object, bool)

    IMAGE_EXTENSIONS = PHOTO | {'.heic', '.heif', '.avif', '.gif'}
    SKIP_DIRS = {'.git', '.venv', '__pycache__', 'MediaForge_Data', 'node_modules', '.cache', '$RECYCLE.BIN', 'System Volume Information'}
    SYSTEM_SCAN_SKIP_DIRS = {'proc', 'sys', 'dev', 'run', 'System', 'Library', 'Windows', 'Program Files', 'Program Files (x86)', 'ProgramData'}

    def __init__(self, source, recursive=True, threshold=6, media_only=False):
        super().__init__()
        sources = source if isinstance(source, (list, tuple, set)) else [source]
        self.sources = sorted({Path(path).expanduser().resolve() for path in sources}, key=lambda path: str(path).casefold())
        self.source = self.sources[0] if self.sources else Path.cwd()
        self.recursive = recursive
        self.threshold = int(threshold)
        self.media_only = bool(media_only)
        self.cancelled = False

    @staticmethod
    def sha256(path, worker):
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            while True:
                if worker.cancelled:
                    return None
                block = stream.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        return digest.digest()

    @staticmethod
    def difference(left, right):
        return (left ^ right).bit_count()

    def image_hash(self, path):
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert('L').resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(image.getdata())
        value = 0
        bit = 0
        for row in range(8):
            for column in range(8):
                if pixels[row * 9 + column] > pixels[row * 9 + column + 1]:
                    value |= 1 << bit
                bit += 1
        # Add average brightness so unrelated flat images (e.g. black and white) don't all hash alike.
        average = sum(pixels) // len(pixels)
        return value | (average << 64)

    def run(self):
        candidates = set()
        media_extensions = self.IMAGE_EXTENSIONS | VIDEO
        if self.media_only:
            self.message.emit('INFO: Letar efter bild- och videofiler i de valda diskarna…')
            self.progress.emit(0, 0)
        skipped_directory_names = {name.casefold() for name in self.SKIP_DIRS}
        system_scan_skips = {name.casefold() for name in self.SYSTEM_SCAN_SKIP_DIRS}
        for source in self.sources:
            if self.cancelled:
                self.scan_completed.emit([], True)
                return
            if not source.exists() or not source.is_dir():
                self.message.emit(f'INFO: Skanningsrot saknas eller kan inte läsas: {source}')
                continue
            if self.recursive:
                def report_walk_error(exc):
                    self.message.emit(f'INFO: Hoppade över en mapp som inte kunde läsas: {exc.filename or exc}')
                for current, directories, names in os.walk(source, onerror=report_walk_error):
                    if self.cancelled:
                        self.scan_completed.emit([], True)
                        return
                    at_root = Path(current) == source
                    directories[:] = sorted(
                        name for name in directories
                        if name.casefold() not in skipped_directory_names
                        and not (at_root and name.casefold() in system_scan_skips)
                    )
                    for name in names:
                        path = Path(current) / name
                        if self.media_only and path.suffix.lower() not in media_extensions:
                            continue
                        if path.is_file():
                            candidates.add(path)
            else:
                try:
                    candidates.update(
                        path for path in source.iterdir()
                        if path.is_file() and (not self.media_only or path.suffix.lower() in media_extensions)
                    )
                except OSError as exc:
                    self.message.emit(f'INFO: Kunde inte läsa mappen {source}: {exc}')
        files = sorted(candidates, key=lambda path: str(path).casefold())
        if not files:
            self.message.emit('INFO: Inga bild-, video- eller andra stödda filer hittades i skanningsmapparna.')
            self.scan_completed.emit([], False)
            return
        supports_modern = register_modern_formats()
        parent = list(range(len(files)))
        path_indices = {path: index for index, path in enumerate(files)}
        rank = [0] * len(files)
        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index
        def union(left, right):
            left, right = find(left), find(right)
            if left == right:
                return
            if rank[left] < rank[right]:
                left, right = right, left
            parent[right] = left
            if rank[left] == rank[right]:
                rank[left] += 1
        exact_seen = {}
        hashes = {}
        tree = None
        image_count = 0
        for index, path in enumerate(files, 1):
            if self.cancelled:
                self.scan_completed.emit([], True)
                return
            try:
                digest = self.sha256(path, self)
                if digest is None:
                    self.scan_completed.emit([], True)
                    return
                hashes[index - 1] = digest
                if digest in exact_seen:
                    union(index - 1, exact_seen[digest])
                else:
                    exact_seen[digest] = index - 1
                if path.suffix.lower() in self.IMAGE_EXTENSIONS and (supports_modern or path.suffix.lower() not in {'.heic', '.heif', '.avif'}):
                    try:
                        image_hash = self.image_hash(path)
                        image_count += 1
                        if tree is None:
                            tree = [image_hash, [index - 1], {}]
                        else:
                            node = tree
                            while True:
                                distance = self.difference(image_hash, node[0])
                                if distance <= self.threshold and node[1]:
                                    union(index - 1, node[1][0])
                                if distance == 0:
                                    node[1].append(index - 1)
                                    break
                                child = node[2].get(distance)
                                if child is None:
                                    node[2][distance] = [image_hash, [index - 1], {}]
                                    break
                                node = child
                            # Query the BK-tree for all previously inserted hashes within the threshold.
                            stack = [tree]
                            while stack:
                                candidate = stack.pop()
                                distance = self.difference(image_hash, candidate[0])
                                if distance <= self.threshold and candidate[1]:
                                    union(index - 1, candidate[1][0])
                                low, high = distance - self.threshold, distance + self.threshold
                                stack.extend(child for edge, child in candidate[2].items() if low <= edge <= high)
                    except Exception:
                        pass  # Unsupported/corrupt image: its exact hash still participates.
            except (OSError, PermissionError) as exc:
                self.message.emit(f'INFO: Hoppade över {path.name}: {exc}')
            self.progress.emit(index, len(files))
        if self.cancelled:
            self.scan_completed.emit([], True)
            return
        components = {}
        for index, path in enumerate(files):
            components.setdefault(find(index), []).append(path)
        groups = []
        for members in components.values():
            if len(members) < 2:
                continue
            digests = [hashes.get(path_indices[path]) for path in members]
            valid_digests = [digest for digest in digests if digest is not None]
            has_exact = len(set(valid_digests)) < len(valid_digests)
            groups.append({
                'kind': 'Identiska filer' if has_exact else 'Visuellt liknande bilder',
                'paths': members,
                'hashes': {str(path): hashes[path_indices[path]].hex() for path in members if path_indices[path] in hashes},
            })
        groups.sort(key=lambda group: (group['kind'], str(group['paths'][0]).casefold()))
        self.message.emit(f'INFO: Skanningen klar. {len(files)} filer och {image_count} bilder analyserades; {len(groups)} dubblettgrupper hittades.')
        self.scan_completed.emit(groups, False)

    def cancel(self):
        self.cancelled = True


class DuplicateQuarantineWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal(int, int)

    def __init__(self, source, paths, quarantine, expected_hashes=None):
        super().__init__()
        sources = source if isinstance(source, (list, tuple, set)) else [source]
        self.sources = [Path(path).expanduser().resolve() for path in sources]
        self.source = self.sources[0] if self.sources else Path.cwd()
        self.paths = [Path(path) for path in paths]
        self.quarantine = Path(quarantine)
        self.expected_hashes = expected_hashes or {}
        self.cancelled = False
        self.moved = 0
        self.failed = 0

    def run(self):
        for index, source in enumerate(self.paths, 1):
            if self.cancelled:
                self.message.emit('INFO: Flytt till karantän avbröts.')
                break
            try:
                expected = self.expected_hashes.get(str(source))
                if expected:
                    digest = hashlib.sha256()
                    with source.open('rb') as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b''):
                            digest.update(block)
                    if digest.hexdigest() != expected:
                        raise RuntimeError('File changed since the duplicate scan; it was not moved.')
                relative = None
                matched_root = None
                for root in self.sources:
                    try:
                        relative = source.relative_to(root)
                        matched_root = root
                        break
                    except ValueError:
                        continue
                if relative is None:
                    raise RuntimeError('File is outside the scanned folders; it was not moved.')
                if len(self.sources) > 1:
                    root_label = (matched_root.anchor.strip('\\/') or matched_root.name or 'root').replace(':', '')
                    target = self.quarantine / root_label / relative
                else:
                    target = self.quarantine / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                stem, suffix = target.stem, target.suffix
                number = 2
                while target.exists():
                    target = target.with_name(f'{stem}_{number}{suffix}')
                    number += 1
                shutil.move(str(source), str(target))
                self.moved += 1
                self.message.emit(f'KLAR: Flyttad till karantän: {source} → {target}')
            except Exception as exc:
                self.failed += 1
                self.message.emit(f'FEL: Kunde inte flytta {source}: {exc}')
            self.progress.emit(index, len(self.paths))
        self.completed.emit(self.moved, self.failed)

    def cancel(self):
        self.cancelled = True


class MusicDVDWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    completed = QtCore.pyqtSignal()
    AUDIO = {'.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wma', '.aiff', '.aif'}
    DVD_LIMIT = 4_500_000_000

    def __init__(self, source, destination, recursive):
        super().__init__()
        self.source = Path(source)
        self.destination = Path(destination)
        self.recursive = recursive
        self.cancelled = False

    def run(self):
        candidates = self.source.rglob('*') if self.recursive else self.source.iterdir()
        files = sorted(p for p in candidates if p.is_file() and p.suffix.lower() in self.AUDIO)
        if not files:
            self.message.emit('Inga ljudfiler hittades (MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WMA, AIFF).')
            self.completed.emit()
            return
        total = sum(p.stat().st_size for p in files)
        if total > self.DVD_LIMIT:
            self.message.emit(f'FEL: Ljudfilerna är {total / 1_000_000_000:.2f} GB och ryms inte på en DVD-5 (ca 4,7 GB).')
            self.completed.emit()
            return
        package = self.destination / 'MUSIK_DVD'
        suffix = 2
        while package.exists():
            package = self.destination / f'MUSIK_DVD_{suffix}'
            suffix += 1
        package.mkdir(parents=True, exist_ok=True)
        used = set()
        for i, source in enumerate(files, 1):
            if self.cancelled:
                self.message.emit('Skapandet avbröts. Ofärdig mapp finns kvar: ' + str(package))
                self.completed.emit()
                return
            try:
                base = source.name
                candidate = base
                n = 2
                while candidate.casefold() in used or (package / candidate).exists():
                    candidate = f'{source.stem}_{n}{source.suffix}'
                    n += 1
                used.add(candidate.casefold())
                shutil.copy2(source, package / candidate)
                self.message.emit(f'Kopierad: {source.name} → {candidate}')
            except Exception as exc:
                self.message.emit(f'FEL: {source.name}: {exc}')
            finally:
                self.progress.emit(i, len(files))
        (package / 'LAS_MIG.txt').write_text(
            'Musik-DVD (data-DVD)\n\nDen här skivan innehåller vanliga musikfiler. Den är redo att brännas som en data-DVD, men är inte DVD-Video och kan därför inte spelas i alla DVD-spelare.\n',
            encoding='utf-8')
        tool = find_iso_tool()
        if tool and not self.cancelled:
            iso = self.destination / f'{package.name}.iso'
            args = [tool, '-V', 'MUSIK_DVD', '-o', str(iso), '-J', '-R', str(package)]
            # xorriso has mkisofs-compatible arguments when called as xorriso -as mkisofs.
            if Path(tool).name == 'xorriso':
                args.insert(1, '-as')
                args.insert(2, 'mkisofs')
            try:
                result = subprocess.run(args, capture_output=True, text=True, timeout=900)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or 'ISO-skapandet misslyckades')
                self.message.emit(f'ISO klar: {iso} (bränn filen som skivavbildning).')
            except Exception as exc:
                self.message.emit(f'INFO: Mapp redo att brännas, men ISO kunde inte skapas: {exc}')
        else:
            self.message.emit('Mapp MUSIK_DVD är klar att brännas som data-DVD. För ISO-installera xorriso, genisoimage eller mkisofs.')
        self.message.emit(f'KLART: {len(files)} musikfiler, {total / 1_000_000_000:.2f} GB → {package}')
        self.completed.emit()


class ConversionWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)

    def __init__(self, files, destination, quality, metadata):
        super().__init__()
        self.files = files
        self.destination = destination
        self.quality = quality
        self.metadata = metadata
        self.cancelled = False

    def run(self):
        if not register_modern_formats():
            self.message.emit('Installera pillow-heif: python -m pip install pillow-heif')
            return
        self.destination.mkdir(parents=True, exist_ok=True)
        for i, source in enumerate(self.files, 1):
            if self.cancelled:
                self.message.emit('Konvertering avbruten.')
                break
            try:
                target = self.destination / (source.stem + '.jpg')
                # Never overwrite either source or an earlier converted file.
                n = 2
                while target.exists() or target.resolve() == source.resolve():
                    target = self.destination / f'{source.stem}_{n}.jpg'
                    n += 1
                with Image.open(source) as original:
                    image = ImageOps.exif_transpose(original)
                    source_exif = image.getexif() if self.metadata else None
                    if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                        rgba = image.convert('RGBA')
                        canvas = Image.new('RGB', image.size, 'white')
                        canvas.paste(rgba, mask=rgba.getchannel('A'))
                        image = canvas
                    else:
                        image = image.convert('RGB')
                    kwargs = dict(quality=self.quality, subsampling=0, optimize=True)
                    if self.metadata:
                        exif = source_exif
                        if exif:
                            exif[274] = 1
                            kwargs['exif'] = exif.tobytes()
                        icc = original.info.get('icc_profile')
                        if icc:
                            kwargs['icc_profile'] = icc
                    image.save(target, 'JPEG', **kwargs)
                self.message.emit(f'JPEG KLAR: {source.name} → {target.name}')
            except Exception as exc:
                self.message.emit(f'KONVERTERINGSFEL: {source.name}: {exc}')
            finally:
                self.progress.emit(i, len(self.files))


def find_blocket_images(page, item_id):
    """Find every unique gallery image ID for this ad, not just first preload."""
    import re
    from html import unescape
    text = unescape(page).replace(chr(92) + '/', '/')
    text = re.sub(r'\\u002[fF]', '/', text)
    # Images can appear as thumbnails (142w), srcsets (1600w), or in JSON.
    # Restrict matches to this exact item's CDN path to exclude recommendations.
    pattern = rf'(?:https?://images\.blocketcdn\.se)?/dynamic/[^/\s"<>]+/item/{re.escape(item_id)}/([a-zA-Z0-9-]{{16,}})'
    ids = list(dict.fromkeys(re.findall(pattern, text)))
    return [f'https://images.blocketcdn.se/dynamic/1600w/item/{item_id}/{image_id}' for image_id in ids]


def blocket_folder_name(page, item_id):
    """Read visible ad title; produce a single safe cross-platform folder name."""
    import re
    from html import unescape
    from html.parser import HTMLParser

    class HeadingParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.inside = False
            self.headings = []
            self.parts = []

        def handle_starttag(self, tag, attrs):
            if tag == 'h1':
                self.inside = True
                self.parts = []

        def handle_data(self, data):
            if self.inside:
                self.parts.append(data)

        def handle_endtag(self, tag):
            if tag == 'h1' and self.inside:
                self.headings.append(' '.join(self.parts))
                self.inside = False

    parser = HeadingParser()
    parser.feed(page)
    title = next((value for value in parser.headings if value.strip()), '')
    if not title:
        match = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', page, re.I)
        title = match.group(1).split('|')[0] if match else f'Annons_{item_id}'
    title = unescape(title)
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', title)
    title = re.sub(r'\s+', ' ', title).strip(' .-_')[:90].rstrip(' .')
    if not title or title.upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
        title = f'Annons_{item_id}'
    return title


class BlocketWorker(QtCore.QThread):
    message = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)

    def __init__(self, urls, destination, quality):
        super().__init__()
        self.urls, self.destination, self.quality = urls, destination, quality
        self.cancelled = False
        self.saved_count = 0
        self.error_count = 0
        self.saved_folders = set()

    def run(self):
        import io
        import re
        import urllib.request
        headers = {'User-Agent': 'Mozilla/5.0 (compatible; PhotoTool/1.0)'}
        self.destination.mkdir(parents=True, exist_ok=True)
        register_modern_formats()
        for i, url in enumerate(self.urls, 1):
            if self.cancelled:
                break
            match = re.fullmatch(r'https://(?:www\.)?blocket\.se/(?:recommerce/forsale|mobility)/item/(\d+)(?:[/?#].*)?', url)
            if not match:
                # A standalone image link can be downloaded and converted to JPEG.
                from urllib.parse import urlparse, unquote
                parsed = urlparse(url)
                if parsed.scheme != 'https' or not parsed.netloc or not parsed.path.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.avif', '.heic')):
                    self.message.emit(f'FEL: Ange en Blocket-annons eller en direkt HTTPS-bildlänk: {url}')
                    self.progress.emit(i, len(self.urls))
                    continue
                try:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=30) as response:
                        if not response.headers.get('Content-Type', '').lower().startswith('image/'):
                            raise ValueError('Länken gav inte en bild')
                        data = response.read(35_000_001)
                    if len(data) > 35_000_000:
                        raise ValueError('Bilden är större än 35 MB')
                    filename = unquote(Path(parsed.path).name)
                    stem = filename
                    while Path(stem).suffix.lower() in {'.webp', '.jpg', '.jpeg', '.png', '.avif', '.heic'}:
                        stem = Path(stem).stem
                    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', stem).strip(' .-_')[:90] or 'bild'
                    folder = self.destination / 'Direkta bilder'
                    folder.mkdir(parents=True, exist_ok=True)
                    target = folder / f'{stem}.jpg'
                    n = 2
                    while target.exists():
                        target = folder / f'{stem}_{n}.jpg'
                        n += 1
                    with Image.open(io.BytesIO(data)) as original:
                        original.load()
                        image = ImageOps.exif_transpose(original).convert('RGBA')
                        canvas = Image.new('RGB', image.size, 'white')
                        canvas.paste(image, mask=image.getchannel('A'))
                        canvas.save(target, 'JPEG', quality=self.quality, subsampling=0, optimize=True)
                    self.saved_count += 1
                    self.saved_folders.add(folder)
                    self.message.emit(f'Direktbild sparad: {target} ({canvas.width} × {canvas.height})')
                except Exception as exc:
                    self.error_count += 1
                    self.message.emit(f'BILDFEL direktlänk: {exc}')
                self.progress.emit(i, len(self.urls))
                continue
            item_id = match.group(1)
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=25) as response:
                    page = response.read(4_000_001)
                if len(page) > 4_000_000:
                    raise ValueError('Annonssidan är för stor')
                html_page = page.decode('utf-8', 'replace')
                links = find_blocket_images(html_page, item_id)
                folder = self.destination / blocket_folder_name(html_page, item_id)
                folder.mkdir(parents=True, exist_ok=True)
                self.message.emit(f'Mapp för annons {item_id}: {folder}')
                if not links:
                    raise ValueError('Inga galleribilder hittades. Sidan kan ha ändrats eller kräva inloggning.')
                self.message.emit(f'Annons {item_id}: hittade {len(links)} unika galleribilder (hämtar samtliga)')
                saved = 0
                for index, image_url in enumerate(links, 1):
                    if self.cancelled:
                        break
                    try:
                        data = None
                        last_error = None
                        for size in ('1600w', '1280w', '960w', 'default'):
                            try:
                                candidate = image_url.replace('/1600w/', f'/{size}/')
                                req = urllib.request.Request(candidate, headers=headers)
                                with urllib.request.urlopen(req, timeout=30) as response:
                                    if not response.headers.get('Content-Type', '').lower().startswith('image/'):
                                        raise ValueError('Svaret är inte en bild')
                                    data = response.read(35_000_001)
                                break
                            except Exception as exc:
                                last_error = exc
                        if data is None:
                            raise RuntimeError(f'Ingen bildstorlek tillgänglig: {last_error}')
                        if len(data) > 35_000_000:
                            raise ValueError('Bilden är för stor')
                        target = folder / f'blocket_{item_id}_{index:02}.jpg'
                        n = 2
                        while target.exists():
                            target = folder / f'blocket_{item_id}_{index:02}_{n}.jpg'
                            n += 1
                        with Image.open(io.BytesIO(data)) as original:
                            original.load()
                            image = ImageOps.exif_transpose(original).convert('RGB')
                            image.save(target, 'JPEG', quality=self.quality, subsampling=0, optimize=True)
                        saved += 1
                        self.saved_count += 1
                        self.saved_folders.add(folder)
                        self.message.emit(f'Sparad {saved}/{len(links)}: {target.name} ({image.width} × {image.height})')
                    except Exception as exc:
                        self.error_count += 1
                        self.message.emit(f'BILDFEL annons {item_id}, bild {index}: {exc}')
                self.message.emit(f'Annons {item_id}: {saved} av {len(links)} bilder sparade')
            except Exception as exc:
                self.error_count += 1
                self.message.emit(f'ANNONSFEL {item_id}: {exc}')
            self.progress.emit(i, len(self.urls))


class PipWorker(QtCore.QThread):
    finished_install = QtCore.pyqtSignal(bool, str)

    def __init__(self, packages):
        super().__init__()
        self.packages = packages

    def run(self):
        import subprocess
        try:
            result = subprocess.run([sys.executable, '-m', 'pip', 'install', '--upgrade', *self.packages], capture_output=True, text=True, timeout=300)
            self.finished_install.emit(result.returncode == 0, (result.stdout + '\\n' + result.stderr)[-3500:])
        except Exception as exc:
            self.finished_install.emit(False, str(exc))


class PhotoCanvas(QtWidgets.QWidget):
    """Preview with a mouse-drag crop rectangle mapped to original pixels."""
    def __init__(self):
        super().__init__()
        self.image = None
        self.selection = None
        self.anchor = None
        self.setMinimumHeight(320)
        self.empty_text = 'Öppna ett foto för att börja redigera'
        self.setMouseTracking(True)

    def set_image(self, image):
        self.image = image
        self.selection = None
        self.update()

    def image_rect(self):
        if self.image is None:
            return QtCore.QRectF()
        w, h = self.image.size
        scale = min(self.width() / w, self.height() / h)
        return QtCore.QRectF((self.width() - w * scale) / 2, (self.height() - h * scale) / 2, w * scale, h * scale)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor('#161a22'))
        if self.image is None:
            painter.setPen(QtGui.QColor('#ced6e3'))
            painter.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        rgb = self.image.convert('RGB')
        data = rgb.tobytes()
        qimage = QtGui.QImage(data, rgb.width, rgb.height, rgb.width * 3, QtGui.QImage.Format.Format_RGB888)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(self.image_rect(), qimage)
        if self.selection:
            painter.setPen(QtGui.QPen(QtGui.QColor('#50cbff'), 2))
            painter.setBrush(QtGui.QColor(80, 203, 255, 45))
            painter.drawRect(self.selection.normalized())

    def mousePressEvent(self, event):
        if self.image and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.anchor = event.position()
            self.selection = QtCore.QRectF(self.anchor, self.anchor)
            self.update()

    def mouseMoveEvent(self, event):
        if self.anchor is not None:
            self.selection = QtCore.QRectF(self.anchor, event.position())
            self.update()

    def mouseReleaseEvent(self, event):
        if self.anchor is not None:
            self.selection = QtCore.QRectF(self.anchor, event.position())
            self.anchor = None
            self.update()

    def crop_box(self):
        if not self.image or not self.selection:
            return None
        rect = self.selection.normalized().intersected(self.image_rect())
        preview = self.image_rect()
        if rect.width() < 4 or rect.height() < 4:
            return None
        w, h = self.image.size
        left = max(0, int((rect.left() - preview.left()) * w / preview.width()))
        top = max(0, int((rect.top() - preview.top()) * h / preview.height()))
        right = min(w, int((rect.right() - preview.left()) * w / preview.width()))
        bottom = min(h, int((rect.bottom() - preview.top()) * h / preview.height()))
        return (left, top, right, bottom) if right > left and bottom > top else None


def straighten_photo(image, angle):
    """Rotate a photo by a small horizon correction, keeping the whole frame."""
    if image.mode == 'RGBA':
        fill = (0, 0, 0, 0)
    elif image.mode == 'LA':
        fill = (0, 0)
    elif image.mode == 'RGB':
        fill = (255, 255, 255)
    elif image.mode == 'L':
        fill = 255
    else:
        image = image.convert('RGBA' if 'transparency' in image.info else 'RGB')
        fill = (0, 0, 0, 0) if image.mode == 'RGBA' else (255, 255, 255)
    return image.rotate(float(angle), resample=Image.Resampling.BICUBIC, expand=True, fillcolor=fill)


def blur_photo_region(image, box):
    """Blur a user-selected rectangular area; never changes the source file."""
    left, top, right, bottom = map(int, box)
    left, top = max(0, left), max(0, top)
    right, bottom = min(image.width, right), min(image.height, bottom)
    if right - left < 3 or bottom - top < 3:
        raise ValueError('Selected area is too small to blur.')
    radius = max(6.0, min(right - left, bottom - top) / 8)
    result = image.copy()
    region = result.crop((left, top, right, bottom)).filter(ImageFilter.GaussianBlur(radius))
    result.paste(region, (left, top))
    return result


def remove_red_eye_region(image, box):
    """Conservatively neutralize strongly red pixels inside a user-selected eye area."""
    left, top, right, bottom = map(int, box)
    left, top = max(0, left), max(0, top)
    right, bottom = min(image.width, right), min(image.height, bottom)
    if right - left < 2 or bottom - top < 2:
        raise ValueError('Selected area is too small for red-eye correction.')
    has_alpha = 'A' in image.getbands()
    rgba = image.convert('RGBA')
    pixels = rgba.load()
    corrected = 0
    for y in range(top, bottom):
        for x in range(left, right):
            red, green, blue, alpha = pixels[x, y]
            if alpha and red >= 55 and red > green * 1.35 and red > blue * 1.35:
                neutral = max(0, min(255, round((green + blue) / 2)))
                pixels[x, y] = (neutral, green, blue, alpha)
                corrected += 1
    if corrected == 0:
        raise ValueError('No strongly red pixels were found in the selected area.')
    return (rgba if has_alpha else rgba.convert('RGB')), corrected


def brand_icon():
    """Load the installed MediaForge icon, then draw a compact fallback if missing."""
    for icon_name in ('fotoverktyg_icon.svg', 'fotoverktyg_icon.png', 'fotoverktyg_icon.ico'):
        icon_path = Path(__file__).resolve().with_name(icon_name)
        if icon_path.is_file():
            icon = QtGui.QIcon(str(icon_path))
            if not icon.isNull():
                return icon
    pix = QtGui.QPixmap(96, 96)
    pix.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor('#101b31'))
    p.drawRoundedRect(2, 2, 92, 92, 22, 22)
    p.setBrush(QtGui.QColor('#13d5d0'))
    p.drawRoundedRect(13, 23, 70, 50, 12, 12)
    p.setBrush(QtGui.QColor('#101b31'))
    p.drawRoundedRect(22, 31, 52, 34, 7, 7)
    path = QtGui.QPainterPath()
    path.moveTo(40, 37)
    path.lineTo(62, 48)
    path.lineTo(40, 60)
    path.closeSubpath()
    p.setBrush(QtGui.QColor('#ffb323'))
    p.drawPath(path)
    p.end()
    return QtGui.QIcon(pix)


def move_to_system_trash(path):
    """Move one selected file to the OS trash/recycle bin; never permanently delete it."""
    path = Path(path).absolute()
    if not path.is_file():
        raise FileNotFoundError(path)
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ('hwnd', wintypes.HWND), ('wFunc', wintypes.UINT),
                ('pFrom', wintypes.LPCWSTR), ('pTo', wintypes.LPCWSTR),
                ('fFlags', wintypes.WORD), ('fAnyOperationsAborted', wintypes.BOOL),
                ('hNameMappings', wintypes.LPVOID), ('lpszProgressTitle', wintypes.LPCWSTR),
            ]

        operation = SHFILEOPSTRUCTW()
        operation.wFunc = 3  # FO_DELETE
        operation.pFrom = str(path) + '\0\0'
        operation.fFlags = 0x0040 | 0x0010 | 0x0004 | 0x0400  # undo, no confirm/UI
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
        if result or operation.fAnyOperationsAborted:
            raise OSError(result or 'Recycle-bin operation was cancelled')
        return
    if sys.platform == 'darwin':
        script = 'on run argv\n tell application "Finder" to delete POSIX file (item 1 of argv)\nend run'
        subprocess.run(['/usr/bin/osascript', '-e', script, str(path)], check=True, capture_output=True, text=True)
        return
    if sys.platform.startswith('linux'):
        gio = shutil.which('gio')
        if gio:
            subprocess.run([gio, 'trash', '--', str(path)], check=True, capture_output=True, text=True)
            return
        for client in ('kioclient6', 'kioclient5'):
            executable = shutil.which(client)
            if executable:
                subprocess.run([executable, 'moveToTrash', str(path)], check=True, capture_output=True, text=True)
                return
    raise RuntimeError('No supported OS trash/recycle-bin service is available; nothing was deleted.')


def autostart_supported():
    return sys.platform in {'win32', 'darwin'} or sys.platform.startswith('linux')


def startup_file():
    if sys.platform == 'win32':
        appdata = Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming'))).expanduser()
        return appdata / 'Microsoft/Windows/Start Menu/Programs/Startup/MediaForge.lnk'
    if sys.platform == 'darwin':
        return Path.home() / 'Library/LaunchAgents/se.fotoverktyg.studio.plist'
    if sys.platform.startswith('linux'):
        config_home = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))).expanduser()
        return config_home / 'autostart' / 'fotoverktyg.desktop'
    raise RuntimeError(f'Autostart is not supported on platform: {sys.platform}')


def autostart_enabled():
    if sys.platform == 'win32':
        shortcut_exists = startup_file().is_file()
        legacy_entry = False
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
                for value_name in ('MediaForge', 'Fotoverktyg'):
                    try:
                        winreg.QueryValueEx(key, value_name)
                        legacy_entry = True
                        break
                    except FileNotFoundError:
                        continue
        except OSError:
            pass
        if legacy_entry:
            try:
                set_autostart(True)
                LOGGER.info('Legacy autostart migrated to the MediaForge startup shortcut and icon')
                return True
            except Exception:
                LOGGER.exception('Could not migrate legacy Windows autostart')
                try:
                    set_autostart(False)
                except Exception:
                    LOGGER.exception('Could not remove an obsolete Windows autostart entry')
                return False
        return shortcut_exists
    if not autostart_supported():
        return False
    return startup_file().exists()


def windows_context_menu_enabled():
    if sys.platform != 'win32':
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Classes\SystemFileAssociations\image\shell\MediaForge'):
            return True
    except OSError:
        return False


def set_windows_context_menu(enabled):
    if sys.platform != 'win32':
        raise RuntimeError('Windows Explorer integration is only available on Windows.')
    import winreg
    app_dir = Path(__file__).resolve().parent
    launcher = app_dir / 'Starta_Fotoverktyg.vbs'
    if not launcher.is_file():
        raise FileNotFoundError(launcher)
    keys = (
        r'Software\Classes\SystemFileAssociations\image\shell\MediaForge',
        r'Software\Classes\SystemFileAssociations\video\shell\MediaForge',
        r'Software\Classes\Directory\shell\MediaForge',
    )
    if enabled:
        command = subprocess.list2cmdline(['wscript.exe', str(launcher)]) + ' "%1"'
        icon = str(app_dir / 'fotoverktyg_icon.ico')
        for relative_key in keys:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, relative_key, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, '', 0, winreg.REG_SZ, 'Open with MediaForge')
                winreg.SetValueEx(key, 'Icon', 0, winreg.REG_SZ, icon)
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, relative_key + r'\command', 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, '', 0, winreg.REG_SZ, command)
    else:
        for relative_key in keys:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, relative_key + r'\command')
            except OSError:
                pass
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, relative_key)
            except OSError:
                pass
    LOGGER.info('Windows Explorer context-menu integration %s', 'enabled' if enabled else 'removed')


def image_viewer_integration_supported():
    return sys.platform in {'win32', 'darwin'} or sys.platform.startswith('linux')


def image_viewer_integration_enabled():
    if sys.platform == 'win32':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\RegisteredApplications') as key:
                winreg.QueryValueEx(key, 'MediaForge')
            return True
        except OSError:
            return False
    if sys.platform == 'darwin':
        return (Path.home() / 'Applications' / 'MediaForge.app' / 'Contents' / 'Resources' / '.mediaforge-managed').is_file()
    if sys.platform.startswith('linux'):
        data_home = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))).expanduser()
        return (data_home / 'applications' / 'mediaforge-viewer.desktop').is_file()
    return False


def _delete_registry_tree(winreg, root, key_path):
    try:
        with winreg.OpenKey(root, key_path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_registry_tree(winreg, root, key_path + '\\' + child)
        winreg.DeleteKey(root, key_path)
    except OSError:
        pass


def set_image_viewer_integration(enabled):
    """Register MediaForge with the OS as an Open With candidate; never set it as default."""
    if not image_viewer_integration_supported():
        raise RuntimeError('Open With integration is not supported on this operating system.')
    app_dir = Path(__file__).resolve().parent
    extensions = sorted(VIEWER_IMAGE_EXTENSIONS)
    if sys.platform == 'win32':
        import winreg
        if enabled:
            launcher = app_dir / 'Starta_Fotoverktyg.vbs'
            if not launcher.is_file():
                raise FileNotFoundError(launcher)
            progid = r'Software\Classes\MediaForge.Image'
            command = subprocess.list2cmdline(['wscript.exe', str(launcher)]) + ' "%1"'
            icon = str(app_dir / 'fotoverktyg_icon.ico')
            registrations = (
                (progid, {'': 'MediaForge image'}),
                (progid + r'\DefaultIcon', {'': icon}),
                (progid + r'\shell\open\command', {'': command}),
                (r'Software\MediaForge\Capabilities', {'ApplicationName': 'MediaForge', 'ApplicationDescription': 'Open image files with MediaForge', 'ApplicationIcon': icon}),
                (r'Software\MediaForge\Capabilities\FileAssociations', {extension: 'MediaForge.Image' for extension in extensions}),
            )
            for key_path, values in registrations:
                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                    for name, value in values.items():
                        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r'Software\RegisteredApplications', 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, 'MediaForge', 0, winreg.REG_SZ, r'Software\MediaForge\Capabilities')
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\RegisteredApplications', 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, 'MediaForge')
            except OSError:
                pass
            _delete_registry_tree(winreg, winreg.HKEY_CURRENT_USER, r'Software\MediaForge')
            _delete_registry_tree(winreg, winreg.HKEY_CURRENT_USER, r'Software\Classes\MediaForge.Image')
    elif sys.platform == 'darwin':
        import plistlib
        import shlex
        bundle = Path.home() / 'Applications' / 'MediaForge.app'
        contents = bundle / 'Contents'
        executable = contents / 'MacOS' / 'MediaForge'
        resources = contents / 'Resources'
        marker = resources / '.mediaforge-managed'
        if enabled:
            if bundle.exists() and not marker.is_file():
                raise FileExistsError(f'Refusing to replace an unmanaged app bundle: {bundle}')
            resources.mkdir(parents=True, exist_ok=True)
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.write_text(
                '#!/bin/sh\nexec /bin/bash ' + shlex.quote(str(app_dir / 'start_mediaforge.sh')) + ' "$@"\n',
                encoding='utf-8',
            )
            executable.chmod(0o755)
            document_types = [{
                'CFBundleTypeName': f'MediaForge {extension.lstrip(".").upper()} image',
                'CFBundleTypeExtensions': [extension.lstrip('.')],
                'CFBundleTypeRole': 'Viewer', 'LSHandlerRank': 'Alternate',
            } for extension in extensions]
            info = {
                'CFBundleDevelopmentRegion': 'en', 'CFBundleExecutable': 'MediaForge',
                'CFBundleIdentifier': 'se.tokke.mediaforge.viewer', 'CFBundleName': 'MediaForge',
                'CFBundlePackageType': 'APPL', 'CFBundleVersion': APP_VERSION,
                'CFBundleDocumentTypes': document_types,
            }
            (contents / 'Info.plist').write_bytes(plistlib.dumps(info))
            marker.write_text('Managed by MediaForge.\n', encoding='utf-8')
            lsregister = Path('/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister')
            if lsregister.is_file():
                subprocess.run([str(lsregister), '-f', str(bundle)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif marker.is_file():
            for path in (executable, contents / 'Info.plist', marker):
                path.unlink(missing_ok=True)
            for directory in (executable.parent, resources, contents, bundle):
                try:
                    directory.rmdir()
                except OSError:
                    break
    else:
        data_home = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))).expanduser()
        desktop_file = data_home / 'applications' / 'mediaforge-viewer.desktop'
        if enabled:
            launcher = app_dir / 'start_mediaforge.sh'
            if not launcher.is_file():
                raise FileNotFoundError(launcher)
            def desktop_quote(value):
                value = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$')
                return '"' + value + '"'
            desktop_file.parent.mkdir(parents=True, exist_ok=True)
            exec_line = f'{desktop_quote("/bin/bash")} {desktop_quote(launcher)} %f'
            mime_types = ';'.join(VIEWER_MIME_TYPES) + ';'
            desktop_file.write_text(
                '[Desktop Entry]\nType=Application\nName=MediaForge\nComment=Browse images with MediaForge\n'
                f'Exec={exec_line}\nIcon={app_dir / "fotoverktyg_icon.png"}\nTerminal=false\n'
                f'MimeType={mime_types}\nCategories=Graphics;Viewer;\n', encoding='utf-8',
            )
            database = shutil.which('update-desktop-database')
            if database:
                subprocess.run([database, str(desktop_file.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            desktop_file.unlink(missing_ok=True)
            database = shutil.which('update-desktop-database')
            if database and desktop_file.parent.exists():
                subprocess.run([database, str(desktop_file.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    LOGGER.info('Image viewer Open With integration %s', 'registered' if enabled else 'removed')


def set_autostart(enabled):
    if not autostart_supported():
        raise RuntimeError(f'Autostart is not supported on platform: {sys.platform}')
    app_dir = Path(__file__).resolve().parent
    if enabled:
        if getattr(sys, 'frozen', False):
            command = [sys.executable]
        elif sys.platform == 'win32':
            vbs_launcher = app_dir / 'Starta_Fotoverktyg.vbs'
            powershell_launcher = app_dir / 'Starta_Fotoverktyg.ps1'
            if vbs_launcher.is_file():
                command = ['wscript.exe', str(vbs_launcher)]
            elif powershell_launcher.is_file():
                command = ['powershell.exe', '-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-File', str(powershell_launcher)]
            else:
                raise RuntimeError('MediaForge-startaren saknas. Autostart använder inte .pyw-filen eftersom den kan visa Python-ikonen.')
        else:
            launcher = app_dir / 'start_mediaforge.sh'
            if not launcher.is_file():
                raise RuntimeError('MediaForge-startaren start_mediaforge.sh saknas. Autostart använder inte .pyw-filen.')
            command = ['/bin/bash', str(launcher)]
    if sys.platform == 'win32':
        import winreg
        shortcut = startup_file()
        if enabled:
            shortcut.parent.mkdir(parents=True, exist_ok=True)
            icon = Path(__file__).resolve().with_name('fotoverktyg_icon.ico')
            if not icon.is_file():
                raise FileNotFoundError(icon)

            def ps_quote(value):
                return "'" + str(value).replace("'", "''") + "'"
            arguments = subprocess.list2cmdline(command[1:])
            script = (
                '$s=(New-Object -ComObject WScript.Shell).CreateShortcut(' + ps_quote(shortcut) + ');'
                '$s.TargetPath=' + ps_quote(command[0]) + ';'
                '$s.Arguments=' + ps_quote(arguments) + ';'
                '$s.WorkingDirectory=' + ps_quote(app_dir) + ';'
                '$s.IconLocation=' + ps_quote(str(icon) + ',0') + ';'
                '$s.Save()'
            )
            subprocess.run(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-Command', script],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        else:
            shortcut.unlink(missing_ok=True)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run', 0, winreg.KEY_SET_VALUE) as key:
                for value_name in ('MediaForge', 'Fotoverktyg'):
                    try:
                        winreg.DeleteValue(key, value_name)
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass
    elif sys.platform == 'darwin':
        import plistlib
        path = startup_file()
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps({'Label': 'se.fotoverktyg.studio', 'ProgramArguments': command, 'RunAtLoad': True}))
        else:
            path.unlink(missing_ok=True)
    else:  # Linux: XDG autostart entry for the current user.
        path = startup_file()
        if enabled:
            args = ' '.join('"' + arg.replace('\\', '\\\\').replace('"', '\\"') + '"' for arg in command)
            path.parent.mkdir(parents=True, exist_ok=True)
            icon = Path(__file__).resolve().with_name('fotoverktyg_icon.png')
            path.write_text('[Desktop Entry]\nType=Application\nName=MediaForge\nExec=' + args + '\nIcon=' + str(icon) + '\nTerminal=false\nX-GNOME-Autostart-enabled=true\n', encoding='utf-8')
            try:
                path.chmod(0o755)
            except OSError:
                pass
        else:
            path.unlink(missing_ok=True)


class LogBridge(QtCore.QObject):
    entry = QtCore.pyqtSignal(str)


class QtLogHandler(logging.Handler):
    def __init__(self, bridge):
        super().__init__()
        self.bridge = bridge
        self.setFormatter(logging.Formatter('%(asctime)s  %(levelname)s  %(message)s', '%H:%M:%S'))

    def emit(self, record):
        self.bridge.entry.emit(self.format(record))


class ComparePreviewWorker(QtCore.QThread):
    original_ready = QtCore.pyqtSignal(QtGui.QImage)
    enhanced_ready = QtCore.pyqtSignal(QtGui.QImage)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, path, maximum_size, sharp, color, clarity, parent=None):
        super().__init__(parent)
        self.path, self.maximum_size = path, maximum_size
        self.sharp, self.color, self.clarity = sharp, color, clarity

    def run(self):
        try:
            original, _ = image_file_to_qimage(self.path, self.maximum_size)
            self.original_ready.emit(original)
            with tempfile.TemporaryDirectory(prefix='mediaforge-compare-') as folder:
                source, output = Path(folder) / 'source.png', Path(folder) / 'preview.png'
                if not original.save(str(source), 'PNG'):
                    raise RuntimeError('Could not prepare image preview')
                enhance(source, output, 1, self.sharp, self.color, self.clarity, False)
                enhanced, _ = image_file_to_qimage(output, self.maximum_size)
                self.enhanced_ready.emit(enhanced)
        except Exception as exc:
            LOGGER.warning('Compare preview failed: %s', exc)
            self.failed.emit(str(exc))


class Window(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('MediaForge')
        self.log_bridge = LogBridge()
        self.log_bridge.entry.connect(self.append_activity_log)
        self.qt_log_handler = QtLogHandler(self.log_bridge)
        LOGGER.addHandler(self.qt_log_handler)
        self.brand = brand_icon()
        self.setWindowIcon(self.brand)
        # Default size adapts to the screen so the window fits small displays
        # and uses large ones well; saved geometry still wins afterwards.
        screen = QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(min(1180, max(760, int(available.width() * 0.86))),
                        available.height())
        else:
            self.resize(1100, 850)
        # Qt uses logical pixels and scales them for each screen automatically.
        # Permit the window to fit smaller desktops; tab areas remain scrollable.
        if screen is not None:
            self.setMinimumSize(min(640, available.width()), min(480, available.height()))
        else:
            self.setMinimumSize(640, 480)
        self.worker = None
        self.dark = False
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main = QtWidgets.QVBoxLayout(central)
        main.setContentsMargins(18, 14, 18, 16)
        main.setSpacing(12)
        brand_header = QtWidgets.QHBoxLayout()
        brand_image = QtWidgets.QLabel()
        brand_image.setPixmap(self.brand.pixmap(QtCore.QSize(48, 48)))
        brand_image.setFixedSize(52, 52)
        brand_image.setToolTip('MediaForge')
        brand_image.setAccessibleName('MediaForge logo')
        brand_header.addWidget(brand_image, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        brand_text = QtWidgets.QVBoxLayout()
        title = QtWidgets.QLabel('MEDIAFORGE')
        title.setObjectName('heroTitle')
        brand_text.addWidget(title)
        subtitle = QtWidgets.QLabel('Photo & Video Toolkit · Ett komplett arbetsflöde för foto och video – originalen förblir orörda.')
        subtitle.setObjectName('subtitle')
        subtitle.setWordWrap(True)
        brand_text.addWidget(subtitle)
        brand_header.addLayout(brand_text, 1)
        main.addLayout(brand_header)
        APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
        self.ui_settings = QtCore.QSettings(str(SETTINGS_FILE), QtCore.QSettings.Format.IniFormat)
        if not SETTINGS_FILE.exists():
            # Move prior OS-level preferences into the app-local settings file.
            legacy_settings = QtCore.QSettings('Tokke2', 'MediaForge')
            for key in legacy_settings.allKeys():
                self.ui_settings.setValue(key, legacy_settings.value(key))
            self.ui_settings.sync()
            legacy_settings.clear()
            legacy_settings.sync()
        try:
            saved_font_size = int(self.ui_settings.value('uiFontSize', 14))
        except (TypeError, ValueError):
            saved_font_size = 14
        if not self.ui_settings.value('uiFontSizeV2', False, type=bool):
            # One-time migration: shift saved sizes up one step on the larger scale.
            saved_font_size = {11: 12, 12: 14, 14: 16, 16: 18}.get(saved_font_size, saved_font_size)
            self.ui_settings.setValue('uiFontSizeV2', True)
            self.ui_settings.sync()
        self.ui_font_size = saved_font_size if saved_font_size in {12, 14, 16, 18} else 14
        saved_hidden_tabs = self.ui_settings.value('hiddenTabs', [])
        self.hidden_tabs = set(map(str, saved_hidden_tabs)) if isinstance(saved_hidden_tabs, (list, tuple, set)) else set()
        self.simple_mode = self.ui_settings.value('simpleMode', True, type=bool)
        self._force_close = False
        saved_geometry = self.ui_settings.value('windowGeometry')
        if saved_geometry:
            try:
                if not self.restoreGeometry(saved_geometry):
                    LOGGER.warning('A sparad fönsterlayout kunde inte återställas')
            except (TypeError, RuntimeError):
                LOGGER.warning('A sparad fönsterlayout kunde inte återställas')
        try:
            frame = self.frameGeometry()
            screen = QtWidgets.QApplication.screenAt(frame.center()) or QtWidgets.QApplication.primaryScreen()
            if screen is not None:
                available = screen.availableGeometry()
                width = min(frame.width(), available.width())
                height = available.height()
                x = min(max(frame.x(), available.x()), available.x() + available.width() - width)
                y = available.y()
                self.setGeometry(x, y, width, height)
        except (AttributeError, RuntimeError):
            pass
        self.ui_language = self.ui_settings.value('language', 'sv')
        self.media_mode = self.ui_settings.value('mediaMode', 'all')
        saved_dark = self.ui_settings.value('darkTheme', True, type=bool)
        self.dark = not saved_dark
        if self.ui_language not in {'sv', 'en'}:
            self.ui_language = 'sv'
        if self.media_mode not in {'all', 'photo', 'video'}:
            self.media_mode = 'all'
        self.top_controls = QtWidgets.QFrame()
        self.top_controls.setObjectName('toolbarPanel')
        preferences = QtWidgets.QHBoxLayout(self.top_controls)
        preferences.setContentsMargins(12, 8, 12, 8)
        preferences.setSpacing(10)
        self.mode_label = QtWidgets.QLabel('Arbetsläge:')
        preferences.addWidget(self.mode_label)
        self.mode_combo = QtWidgets.QComboBox()
        for label, value in [('Alla', 'all'), ('Foto', 'photo'), ('Video', 'video')]:
            self.mode_combo.addItem(label, value)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(self.media_mode)))
        preferences.addWidget(self.mode_combo)
        self.language_label = QtWidgets.QLabel('Språk:')
        preferences.addWidget(self.language_label)
        self.language_combo = QtWidgets.QComboBox()
        self.language_combo.addItem('Svenska', 'sv')
        self.language_combo.addItem('English', 'en')
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(self.ui_language)))
        preferences.addWidget(self.language_combo)
        preferences.addStretch()
        main.addWidget(self.top_controls)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setMovable(True)
        self.tabs.tabBar().setUsesScrollButtons(True)
        main.addWidget(self.tabs)
        self.no_tabs_panel = QtWidgets.QLabel('Inga flikar visas. Öppna menyn Flikar och markera de flikar du vill använda.')
        self.no_tabs_panel.setObjectName('emptyTabsHint')
        self.no_tabs_panel.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.no_tabs_panel.setWordWrap(True)
        self.no_tabs_panel.setMinimumHeight(160)
        self.no_tabs_panel.hide()
        main.addWidget(self.no_tabs_panel)
        QtCore.QTimer.singleShot(200, self.offer_missing_dependencies)
        image_tab = QtWidgets.QWidget()
        image_tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(image_tab, 'Bildförbättring')
        self.editor_image = None
        self.editor_source = None
        self.editor_history = []
        self.library_paths = []
        self.library_scan_worker = None
        self.library_thumbnail_indices = []
        self.library_thumbnail_timer_pending = False
        self.library_populate_cursor = 0
        self.library_current_qimage = None
        self.library_pending_selection = None
        self.build_library_tab()
        self.build_editor_tab()
        self.build_conversion_tab()
        self.build_image_optimize_tab()
        self.build_duplicate_tab()
        self.build_color_profile_tab()
        self.build_video_tab()
        self.build_slideshow_tab()
        self.build_video_audio_tab()
        self.build_video_stabilize_tab()
        self.build_audio_cleanup_tab()
        self.build_codec_report_tab()
        self.build_music_dvd_tab()
        self.build_blocket_tab()
        self.build_web_tab()
        self.build_log_tab()
        iv = QtWidgets.QVBoxLayout(image_tab)
        iv.addWidget(QtWidgets.QLabel('Förstora, förbättra färger och skärp foton. Video kopieras utan bildförbättring.'))
        image_preset_row = QtWidgets.QHBoxLayout()
        self.image_preset_label = QtWidgets.QLabel('Snabbinställning:')
        image_preset_row.addWidget(self.image_preset_label)
        self.image_preset_combo = QtWidgets.QComboBox()
        self.image_preset_combo.addItem('Manuell (anpassa själv)', 'manual')
        self.image_preset_combo.addItem('Webbpublicering · 1×', 'web')
        self.image_preset_combo.addItem('Sociala medier · 2×', 'social')
        self.image_preset_combo.addItem('Arkiv · ingen bildförbättring', 'archive')
        self.image_preset_label.setBuddy(self.image_preset_combo)
        self.image_preset_combo.setToolTip('Välj en bildförinställning och justera sedan inställningarna vid behov.')
        self.image_preset_combo.setAccessibleDescription('Välj en bildförinställning och justera sedan inställningarna vid behov.')
        self.image_preset_combo.currentIndexChanged.connect(self.apply_image_preset)
        image_preset_row.addWidget(self.image_preset_combo)
        image_preset_row.addStretch()
        iv.addLayout(image_preset_row)
        self.enhance_box = QtWidgets.QCheckBox('Förbättra bilder (annars kopieras de oförändrade)')
        self.enhance_box.setChecked(True)
        iv.addWidget(self.enhance_box)
        self.factor = QtWidgets.QComboBox()
        self.factor.addItems(['1× (bara färg/skärpa)', '2×', '3×', '4×'])
        self.factor.setCurrentIndex(1)
        iv.addWidget(QtWidgets.QLabel('Förstoring'))
        iv.addWidget(self.factor)
        self.sliders = {}
        for label, default in [('Skärpa', 65), ('Färgstyrka', 55), ('Klarhet/kontrast', 45)]:
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(label))
            slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(default)
            row.addWidget(slider)
            number = QtWidgets.QLabel(str(default))
            slider.valueChanged.connect(lambda value, n=number: n.setText(str(value)))
            row.addWidget(number)
            iv.addLayout(row)
            self.sliders[label] = slider
        self.keep_exif = QtWidgets.QCheckBox('Behåll befintlig EXIF vid export (kan innehålla GPS/programnamn)')
        iv.addWidget(self.keep_exif)
        self.watermark_box = QtWidgets.QCheckBox('Lägg till vattenstämpel')
        iv.addWidget(self.watermark_box)
        watermark_row = QtWidgets.QHBoxLayout()
        watermark_row.addWidget(QtWidgets.QLabel('Text'))
        self.watermark_text = QtWidgets.QLineEdit('© MediaForge')
        watermark_row.addWidget(self.watermark_text)
        iv.addLayout(watermark_row)
        watermark_row2 = QtWidgets.QHBoxLayout()
        watermark_row2.addWidget(QtWidgets.QLabel('Placering'))
        self.watermark_position = QtWidgets.QComboBox()
        self.watermark_position.addItems(['Nere höger', 'Nere vänster', 'Upp höger', 'Upp vänster', 'Mitt'])
        watermark_row2.addWidget(self.watermark_position)
        watermark_row2.addWidget(QtWidgets.QLabel('Opacitet'))
        self.watermark_opacity = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.watermark_opacity.setRange(5, 100)
        self.watermark_opacity.setValue(55)
        watermark_row2.addWidget(self.watermark_opacity)
        iv.addLayout(watermark_row2)
        self._applying_image_preset = False
        self.enhance_box.toggled.connect(self.mark_image_preset_manual)
        self.factor.currentIndexChanged.connect(self.mark_image_preset_manual)
        self.keep_exif.toggled.connect(self.mark_image_preset_manual)
        for slider in self.sliders.values():
            slider.valueChanged.connect(self.mark_image_preset_manual)
        iv.addStretch()

        date_tab = QtWidgets.QWidget()
        date_tab.setProperty('mediaMode', 'both')
        self.tabs.addTab(date_tab, 'Datum & EXIF')
        dv = QtWidgets.QVBoxLayout(date_tab)
        self.absolute = QtWidgets.QRadioButton('Sätt samma datum på alla filer')
        self.absolute.setChecked(True)
        self.offset = QtWidgets.QRadioButton('Flytta varje fils befintliga datum')
        dv.addWidget(self.absolute)
        dv.addWidget(self.offset)
        self.date_edit = QtWidgets.QDateTimeEdit(QtCore.QDateTime.currentDateTime())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat('yyyy-MM-dd HH:mm:ss')
        dv.addWidget(self.date_edit)
        row = QtWidgets.QHBoxLayout()
        self.sign = QtWidgets.QComboBox()
        self.sign.addItems(['+ Lägg till', '− Dra ifrån'])
        row.addWidget(self.sign)
        self.offset_spins = []
        for label, maximum in [('dagar', 9999), ('timmar', 23), ('minuter', 59), ('sekunder', 59)]:
            spin = QtWidgets.QSpinBox()
            spin.setRange(0, maximum)
            spin.setSuffix(' ' + label)
            row.addWidget(spin)
            self.offset_spins.append(spin)
        dv.addLayout(row)
        self.meta = QtWidgets.QCheckBox('Ändra EXIF/video-datum')
        self.meta.setChecked(True)
        self.fs = QtWidgets.QCheckBox('Ändra filens tidsstämpel (skapad där det stöds)')
        self.fs.setChecked(True)
        self.strip = QtWidgets.QCheckBox('Ta bort programnamn i metadata')
        self.strip.setChecked(True)
        self.remove_all = QtWidgets.QCheckBox('Radera ALL befintlig EXIF/metadata (datum skrivs tillbaka om valt)')
        for box in (self.meta, self.fs, self.strip, self.remove_all):
            dv.addWidget(box)
        dv.addWidget(QtWidgets.QLabel('ExifTool rekommenderas för HEIC, PNG, RAW och video. Utan det krävs piexif för JPEG/TIFF.'))
        dv.addStretch()

        self.processing_panel = QtWidgets.QWidget()
        processing_layout = QtWidgets.QVBoxLayout(self.processing_panel)
        processing_layout.setContentsMargins(0, 0, 0, 0)
        processing_layout.setSpacing(8)
        common = QtWidgets.QGroupBox('Mappjobb — kopior i arkivmappen')
        self.files_group = common
        processing_layout.addWidget(common)
        self.batch_estimate_stats = None
        self.batch_eta_seconds = None
        self.batch_eta_status = 'Välj källmapp och beräkna förhandsuppskattning av filer, diskutrymme och återstående tid.'
        self.batch_estimate_label = QtWidgets.QLabel(self.translated(self.batch_eta_status))
        self.batch_estimate_label.setWordWrap(True)
        self.batch_estimate_label.setAccessibleName(self.translated('Beräkning av tid och diskutrymme'))
        self.batch_estimate_label.setToolTip(self.translated('Utrymmet uppskattas från källfilernas storlek. I överskrivningsläge behövs tillfälligt ungefär storleken på den största filen; bearbetning kan ändra resultatstorleken. Tidsprognosen bygger på uppmätt hastighet under det aktuella jobbet.'))
        processing_layout.addWidget(self.batch_estimate_label)
        form = QtWidgets.QGridLayout(common)
        self.source = DropEdit()
        self.source.setText(str(self.ui_settings.value('sourceFolder', '')))
        self.source.setPlaceholderText('Dra en mapp hit eller välj mapp…')
        form.addWidget(QtWidgets.QLabel('Källmapp'), 0, 0)
        form.addWidget(self.source, 0, 1)
        browse = QtWidgets.QPushButton('📁 Välj…')
        browse.clicked.connect(self.browse)
        form.addWidget(browse, 0, 2)
        self.archive = QtWidgets.QLineEdit(self.load_output_setting('archiveFolder', OUTPUT_DIR / 'Processed'))
        form.addWidget(QtWidgets.QLabel('Arkivmapp'), 1, 0)
        form.addWidget(self.archive, 1, 1)
        dest = QtWidgets.QPushButton('📁 Välj…')
        dest.clicked.connect(self.browse_archive)
        form.addWidget(dest, 1, 2)
        self.archive_browse_button = dest
        self.recursive = QtWidgets.QCheckBox('Inkludera undermappar')
        self.recursive.setChecked(True)
        self.structure = QtWidgets.QCheckBox('Bevara mappstruktur')
        self.structure.setChecked(True)
        self.overwrite = QtWidgets.QCheckBox('Skriv över arkivfiler')
        for x, box in enumerate((self.recursive, self.structure, self.overwrite)):
            form.addWidget(box, 2, x)
        self.output_mode_label = QtWidgets.QLabel('Resultatläge')
        form.addWidget(self.output_mode_label, 3, 0)
        self.output_mode = QtWidgets.QComboBox()
        self.output_mode.addItem('Spara bearbetade kopior i arkivmappen', 'archive')
        self.output_mode.addItem('Spara ny _rensad-kopia i källmappen', 'same_folder')
        self.output_mode.addItem('Skriv över originalfiler i källmappen', 'overwrite')
        form.addWidget(self.output_mode, 3, 1, 1, 2)
        self.output_mode_hint = QtWidgets.QLabel()
        self.output_mode_hint.setWordWrap(True)
        form.addWidget(self.output_mode_hint, 4, 0, 1, 3)
        self.pipeline_label = QtWidgets.QLabel('Efter bearbetning')
        form.addWidget(self.pipeline_label, 5, 0)
        self.folder_pipeline = QtWidgets.QComboBox()
        self.folder_pipeline.addItem('Behåll vald mappstruktur', 'standard')
        self.folder_pipeline.addItem('Sortera i Bilder och Videor', 'media_type')
        self.folder_pipeline.setToolTip('Arbetsflöde: bearbeta och sortera resultaten i Bilder/Videor.')
        form.addWidget(self.folder_pipeline, 5, 1, 1, 2)
        self.output_mode.currentIndexChanged.connect(self.update_processing_output_mode)
        self.folder_pipeline.currentIndexChanged.connect(self.update_processing_output_mode)
        self.output_mode.currentIndexChanged.connect(self.invalidate_batch_estimate)
        self.source.textChanged.connect(self.invalidate_batch_estimate)
        self.archive.textChanged.connect(self.invalidate_batch_estimate)
        self.recursive.toggled.connect(self.invalidate_batch_estimate)
        self.watch_folder_checkbox = QtWidgets.QCheckBox('Bevaka källmappen och fråga innan nya filer behandlas')
        self.watch_folder_checkbox.setToolTip('Nya filer identifieras och MediaForge frågar innan något bearbetas.')
        self.watch_folder_checkbox.setAccessibleDescription(self.watch_folder_checkbox.toolTip())
        self.watch_folder_checkbox.toggled.connect(self.toggle_folder_watch)
        processing_layout.addWidget(self.watch_folder_checkbox)
        buttons = QtWidgets.QHBoxLayout()
        processing_layout.addLayout(buttons)
        export = QtWidgets.QPushButton('Exportera logg')
        export.clicked.connect(self.export_log)
        buttons.addWidget(export)
        buttons.addStretch()
        self.estimate_button = QtWidgets.QPushButton('Beräkna tid och diskutrymme')
        self.estimate_button.clicked.connect(self.estimate_batch)
        self.estimate_button.setAccessibleName(self.translated('Beräkna tid och diskutrymme'))
        buttons.addWidget(self.estimate_button)
        self.go = QtWidgets.QPushButton('⚙️ Bearbeta alla filer i mappen')
        self.go.clicked.connect(lambda: self.start())
        buttons.addWidget(self.go)
        self.stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        buttons.addWidget(self.stop)
        main.addWidget(self.processing_panel)
        self.progress = ProgressBar()
        self.progress.setMaximumHeight(18)
        self.progress.hide()
        main.addWidget(self.progress)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1000)
        self.log.setMaximumHeight(120)
        self.log.hide()
        main.addWidget(self.log)
        self.wrap_tab_contents()
        all_tab_keys = {str(self.tabs.widget(index).property('tabVisibilityKey')) for index in range(self.tabs.count())}
        if not self.ui_settings.value('tabVisibilityConfigured', False, type=bool):
            # Start with a small, useful set rather than an empty window. Advanced tools
            # remain available by turning off Simple mode or using the Tabs menu.
            self.hidden_tabs.clear()
            self.ui_settings.setValue('hiddenTabs', [])
            self.ui_settings.setValue('tabVisibilityConfigured', True)
            self.ui_settings.sync()
        elif not self.ui_settings.contains('simpleMode') and self.hidden_tabs == all_tab_keys:
            # Older versions marked every tab hidden on first launch. Migrate that
            # unusable default once so the new simple workspace opens with core tools.
            self.hidden_tabs.clear()
            self.ui_settings.setValue('hiddenTabs', [])
            self.ui_settings.sync()
        if not self.ui_settings.contains('simpleMode'):
            self.ui_settings.setValue('simpleMode', self.simple_mode)
            self.ui_settings.sync()
        self.restore_tab_order()
        self.tabs.tabBar().tabMoved.connect(self.persist_tab_order)
        self.mode_combo.currentIndexChanged.connect(self.change_media_mode)
        self.language_combo.currentIndexChanged.connect(self.change_ui_language)
        self.apply_media_mode()
        preferred_tab_key = str(self.ui_settings.value('lastTabId', ''))
        preferred_tab = next((i for i in range(self.tabs.count()) if self.tabs.widget(i).property('tabVisibilityKey') == preferred_tab_key), -1)
        if preferred_tab >= 0 and self.tabs.isTabVisible(preferred_tab):
            self.tabs.setCurrentIndex(preferred_tab)
        else:
            last_tab = int(self.ui_settings.value('lastTab', 0))
            if 0 <= last_tab < self.tabs.count() and self.tabs.isTabVisible(last_tab):
                self.tabs.setCurrentIndex(last_tab)
        self.restore_preferences()
        self.apply_language()
        for button in self.findChildren(QtWidgets.QPushButton):
            button.clicked.connect(lambda checked=False, b=button: LOGGER.info('Knapp: %s', b.text()))
        self.toggle_theme()
        self.auto_update_timer = QtCore.QTimer(self)
        self.auto_update_timer.setSingleShot(True)
        self.auto_update_timer.timeout.connect(self.run_scheduled_update_check)
        self.git_update_worker = None
        self._git_update_worker_active = False
        self._git_update_restart_pending = False
        self.setup_system_tray()
        self.setup_menu_bar()
        self.folder_watch = QtCore.QFileSystemWatcher(self)
        self.folder_watch.directoryChanged.connect(self.schedule_folder_watch_scan)
        self.folder_watch_debounce = QtCore.QTimer(self)
        self.folder_watch_debounce.setSingleShot(True)
        self.folder_watch_debounce.timeout.connect(self.scan_watched_folder)
        self.folder_watch_poll = QtCore.QTimer(self)
        self.folder_watch_poll.setInterval(15000)
        self.folder_watch_poll.timeout.connect(self.scan_watched_folder)
        self.watched_folder_root = None
        self.watched_folder_snapshot = {}
        self.watched_folder_pending = {}
        self.keep_awake_process = None
        self.keep_awake_active = False
        self.keep_awake_timer = QtCore.QTimer(self)
        self.keep_awake_timer.setInterval(1000)
        self.keep_awake_timer.timeout.connect(self.update_keep_awake_state)
        if self.keep_awake_action.isChecked():
            self.keep_awake_timer.start()
        self.apply_accessibility_labels()
        self.schedule_auto_update_check(initial=True)
        LOGGER.info('Fönstret öppnat; loggfil: %s', LOG_FILE)

    def setup_menu_bar(self):
        self.shortcut_modifier = 'Meta' if sys.platform == 'darwin' else 'Ctrl'
        bar = self.menuBar()
        self.file_menu = bar.addMenu('')
        self.choose_source_action = QtGui.QAction('', self)
        self.choose_source_action.setShortcut(QtGui.QKeySequence(QtGui.QKeySequence.StandardKey.Open))
        self.choose_source_action.triggered.connect(self.browse)
        self.file_menu.addAction(self.choose_source_action)
        self.choose_archive_action = QtGui.QAction('', self)
        self.choose_archive_action.setShortcut(QtGui.QKeySequence(f'{self.shortcut_modifier}+Shift+O'))
        self.choose_archive_action.triggered.connect(self.browse_archive)
        self.file_menu.addAction(self.choose_archive_action)
        self.process_folder_action = QtGui.QAction('', self)
        self.process_folder_action.setShortcut(QtGui.QKeySequence(f'{self.shortcut_modifier}+Return'))
        self.process_folder_action.triggered.connect(lambda: self.start())
        self.file_menu.addAction(self.process_folder_action)
        self.file_menu.addSeparator()
        self.file_exit_action = QtGui.QAction('', self)
        self.file_exit_action.setShortcut(QtGui.QKeySequence(QtGui.QKeySequence.StandardKey.Quit))
        self.file_exit_action.triggered.connect(self.quit_application)
        self.file_menu.addAction(self.file_exit_action)

        self.view_menu = bar.addMenu('')
        self.theme_action = QtGui.QAction('', self)
        self.theme_action.setCheckable(True)
        self.theme_action.triggered.connect(self.toggle_theme)
        self.view_menu.addAction(self.theme_action)
        self.simple_mode_action = QtGui.QAction('', self)
        self.simple_mode_action.setCheckable(True)
        self.simple_mode_action.setChecked(self.simple_mode)
        self.simple_mode_action.toggled.connect(self.change_simple_mode)
        self.view_menu.addAction(self.simple_mode_action)
        self.font_size_menu = self.view_menu.addMenu('')
        self.font_size_group = QtGui.QActionGroup(self)
        self.font_size_group.setExclusive(True)
        self.font_size_actions = {}
        for size, label in ((12, 'Mindre'), (14, 'Standard'), (16, 'Större'), (18, 'Extra stor')):
            action = QtGui.QAction('', self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, value=size: self.set_ui_font_size(value))
            self.font_size_group.addAction(action)
            self.font_size_menu.addAction(action)
            self.font_size_actions[size] = action
        self.tab_navigation_menu = self.view_menu.addMenu('')
        self.tab_navigation_actions = []
        for visible_slot in range(1, 10):
            action = QtGui.QAction(self)
            action.setShortcut(QtGui.QKeySequence(f'{self.shortcut_modifier}+{visible_slot}'))
            action.setShortcutContext(QtCore.Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(lambda _checked=False, slot=visible_slot - 1: self.activate_visible_tab(slot))
            self.addAction(action)
            self.tab_navigation_menu.addAction(action)
            self.tab_navigation_actions.append(action)
        self.tab_visibility_menu = bar.addMenu('')

        self.tools_menu = bar.addMenu('')
        self.deps_action = QtGui.QAction('', self)
        self.deps_action.triggered.connect(self.manage_dependencies)
        self.tools_menu.addAction(self.deps_action)
        self.packages_update_action = QtGui.QAction('', self)
        self.packages_update_action.triggered.connect(self.update_all_python_packages)
        self.tools_menu.addAction(self.packages_update_action)
        self.tools_menu.addSeparator()
        self.autostart_action = QtGui.QAction('', self)
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(autostart_enabled())
        self.autostart_action.setEnabled(autostart_supported())
        if not autostart_supported():
            self.autostart_action.setToolTip(self.translated('Autostart is supported on Windows, macOS and Linux only.'))
        self.autostart_action.toggled.connect(self.change_autostart)
        self.tools_menu.addAction(self.autostart_action)
        self.minimize_to_tray_action = QtGui.QAction('', self)
        self.minimize_to_tray_action.setCheckable(True)
        self.minimize_to_tray_action.setChecked(self.ui_settings.value('minimizeToTray', False, type=bool))
        self.minimize_to_tray_action.setEnabled(QtWidgets.QSystemTrayIcon.isSystemTrayAvailable())
        self.minimize_to_tray_action.toggled.connect(self.change_minimize_to_tray)
        self.tools_menu.addAction(self.minimize_to_tray_action)
        self.windows_context_action = QtGui.QAction('', self)
        self.windows_context_action.setCheckable(True)
        self.windows_context_action.setChecked(windows_context_menu_enabled())
        self.windows_context_action.setEnabled(sys.platform == 'win32')
        if sys.platform != 'win32':
            self.windows_context_action.setToolTip(self.translated('Windows Explorer integration is only available on Windows.'))
        self.windows_context_action.toggled.connect(self.change_windows_context_menu)
        self.tools_menu.addAction(self.windows_context_action)
        self.viewer_integration_action = QtGui.QAction('', self)
        self.viewer_integration_action.setCheckable(True)
        self.viewer_integration_action.setChecked(image_viewer_integration_enabled())
        self.viewer_integration_action.setEnabled(image_viewer_integration_supported())
        self.viewer_integration_action.setToolTip(self.translated('Standardprogram ändras inte. Välj MediaForge manuellt i operativsystemets inställningar.'))
        self.viewer_integration_action.toggled.connect(self.change_image_viewer_integration)
        self.tools_menu.addAction(self.viewer_integration_action)
        self.keep_awake_action = QtGui.QAction('', self)
        self.keep_awake_action.setCheckable(True)
        self.keep_awake_action.setChecked(self.ui_settings.value('keepAwakeDuringJobs', False, type=bool))
        self.keep_awake_action.setEnabled(sys.platform in {'win32', 'darwin'} or sys.platform.startswith('linux'))
        self.keep_awake_action.toggled.connect(self.change_keep_awake)
        self.tools_menu.addAction(self.keep_awake_action)
        self.auto_update_action = QtGui.QAction('', self)
        self.auto_update_action.setCheckable(True)
        self.auto_update_action.setChecked(self.ui_settings.value('autoUpdateCheck', True, type=bool))
        self.auto_update_action.toggled.connect(self.change_auto_update_check)
        self.tools_menu.addAction(self.auto_update_action)
        self.tools_action = QtGui.QAction('', self)
        self.tools_action.triggered.connect(self.show_tools_dialog)
        self.tools_menu.addAction(self.tools_action)
        self.donate_action = QtGui.QAction('', self)
        self.donate_action.triggered.connect(self.open_donation)

        self.help_menu = bar.addMenu('')
        self.support_action = QtGui.QAction('', self)
        self.support_action.setShortcut(QtGui.QKeySequence(QtGui.QKeySequence.StandardKey.HelpContents))
        self.support_action.triggered.connect(self.open_support_page)
        self.help_menu.addAction(self.support_action)
        self.tutorial_action = QtGui.QAction('', self)
        self.tutorial_action.triggered.connect(self.show_guided_tutorial)
        self.help_menu.addAction(self.tutorial_action)
        self.shortcuts_action = QtGui.QAction('', self)
        self.shortcuts_action.setShortcut(QtGui.QKeySequence('Ctrl+?'))
        self.shortcuts_action.triggered.connect(self.show_shortcuts_dialog)
        self.help_menu.addAction(self.shortcuts_action)
        self.release_update_action = QtGui.QAction('', self)
        self.release_update_action.triggered.connect(self.check_release_update)
        self.help_menu.addAction(self.release_update_action)
        self.error_log_action = QtGui.QAction('', self)
        self.error_log_action.triggered.connect(self.open_error_log)
        self.help_menu.addAction(self.error_log_action)
        self.help_menu.addAction(self.donate_action)
        self.help_menu.addSeparator()
        self.license_action = QtGui.QAction('', self)
        self.license_action.triggered.connect(self.show_license_dialog)
        self.help_menu.addAction(self.license_action)
        self.retranslate_menu_bar()

    def activate_visible_tab(self, visible_slot):
        visible_indices = [index for index in range(self.tabs.count()) if self.tabs.isTabVisible(index)]
        if 0 <= visible_slot < min(len(visible_indices), len(self.tab_navigation_actions)):
            self.tabs.setCurrentIndex(visible_indices[visible_slot])
            self.tabs.setFocus(QtCore.Qt.FocusReason.ShortcutFocusReason)

    def retranslate_menu_bar(self):
        self.file_menu.setTitle(self.translated('Fil'))
        self.choose_source_action.setText(self.translated('Välj källmapp…'))
        self.choose_archive_action.setText(self.translated('Välj arkivmapp…'))
        self.process_folder_action.setText(self.translated('Bearbeta mappjobb…'))
        self.file_exit_action.setText(self.translated('Avsluta'))
        self.view_menu.setTitle(self.translated('Visa'))
        self.theme_action.setText(self.translated('Mörkt tema'))
        self.theme_action.setChecked(self.dark)
        self.simple_mode_action.setText(self.translated('Enkelt läge – vanliga verktyg'))
        self.simple_mode_action.setChecked(self.simple_mode)
        self.font_size_menu.setTitle(self.translated('Textstorlek'))
        for size, label in ((12, 'Mindre'), (14, 'Standard'), (16, 'Större'), (18, 'Extra stor')):
            key = 'Extra stor' if label == 'Extra stor' else label
            self.font_size_actions[size].setText(self.translated(key))
            self.font_size_actions[size].setChecked(self.ui_font_size == size)
        self.tab_navigation_menu.setTitle(self.translated('Välj flik'))
        for index, action in enumerate(self.tab_navigation_actions, 1):
            action.setText(self.translated('Flik {index}').format(index=index))
        self.tab_visibility_menu.setTitle(self.translated('Flikar'))
        self.tools_menu.setTitle(self.translated('Verktyg'))
        self.deps_action.setText(self.translated('Kontrollera/installera Python-tillägg…'))
        self.packages_update_action.setText(self.translated('Uppdatera alla Python-paket (starta om)…'))
        self.release_update_action.setText(self.translated('Sök efter uppdatering…'))
        self.autostart_action.setText(self.translated('Starta automatiskt vid inloggning'))
        self.minimize_to_tray_action.setText(self.translated('Stäng/minimera till systemfältet'))
        self.windows_context_action.setText(self.translated('Visa MediaForge i Utforskaren (högerklicksmeny)'))
        self.viewer_integration_action.setText(self.translated('Registrera MediaForge som bildvisare'))
        self.viewer_integration_action.setToolTip(self.translated('Standardprogram ändras inte. Välj MediaForge manuellt i operativsystemets inställningar.'))
        self.keep_awake_action.setText(self.translated('Håll datorn vaken under jobb'))
        self.auto_update_action.setText(self.translated('Automatisk uppdatering kl. 00:00'))
        self.tools_action.setText(self.translated('Externa verktyg…'))
        self.donate_action.setText(self.translated('Stöd utvecklingen · Donationer'))
        self.license_action.setText(self.translated('Licens och användningsrättigheter'))
        self.help_menu.setTitle(self.translated('Hjälp'))
        self.support_action.setText(self.translated('Hjälp och support'))
        self.tutorial_action.setText(self.translated('Interaktiv guide…'))
        self.shortcuts_action.setText(self.translated('Tangentbordsgenvägar…'))
        self.error_log_action.setText(self.translated('Öppna fellogg'))
        self.refresh_tab_visibility_menu()

    def wrap_tab_contents(self):
        self.tab_wrappers = {}
        for index in range(self.tabs.count()):
            widget = self.tabs.widget(index)
            title = self.tabs.tabText(index)
            # Remove before reparenting: adding the page to a layout otherwise
            # removes it from QTabWidget automatically and shifts every index.
            self.tabs.removeTab(index)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            # Constrain the tab content to a readable width and center it, so
            # wide windows do not stretch form fields across the whole screen.
            # Workspace tabs (library, editor) get a wider limit.
            wide = bool(widget.property('wideContent'))
            widget.setMaximumWidth(1760 if wide else 1080)
            container = QtWidgets.QWidget()
            container_layout = QtWidgets.QHBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            container_layout.addStretch(1)
            container_layout.addWidget(widget)
            container_layout.addStretch(1)
            scroll.setWidget(container)
            media_mode = widget.property('mediaMode')
            if media_mode is not None:
                scroll.setProperty('mediaMode', media_mode)
            self.tabs.insertTab(index, scroll, title)
            scroll.setProperty('tabVisibilityKey', title)
            self.tab_wrappers[widget] = scroll

    def refresh_tab_visibility_menu(self):
        self.tab_visibility_menu.clear()
        show_all = self.tab_visibility_menu.addAction(self.translated('Visa alla flikar'))
        show_all.triggered.connect(self.show_all_tabs)
        hide_all = self.tab_visibility_menu.addAction(self.translated('Dölj alla flikar'))
        hide_all.triggered.connect(self.hide_all_tabs)
        self.tab_visibility_menu.addSeparator()
        for index in range(self.tabs.count()):
            widget = self.tabs.widget(index)
            key = str(widget.property('tabVisibilityKey'))
            category = widget.property('mediaMode') or 'both'
            in_mode = self.media_mode == 'all' or category == 'both' or category == self.media_mode
            action = self.tab_visibility_menu.addAction(self.tabs.tabText(index))
            action.setCheckable(True)
            action.setChecked(self.tabs.isTabVisible(index))
            action.setEnabled(in_mode)
            action.setToolTip(self.translated('Markera för att visa fliken; avmarkera för att dölja den.') if in_mode else self.translated('Fliken visas inte i valt arbetsläge.'))
            action.setData(key)
            action.triggered.connect(lambda checked=False, tab_key=key: self.set_user_tab_visible(tab_key, checked))
        visible_count = sum(1 for index in range(self.tabs.count()) if self.tabs.isTabVisible(index))
        for slot, action in enumerate(getattr(self, 'tab_navigation_actions', [])):
            action.setEnabled(slot < visible_count)

    def set_user_tab_visible(self, tab_key, visible):
        if visible:
            self.hidden_tabs.discard(tab_key)
        else:
            self.hidden_tabs.add(tab_key)
        self.ui_settings.setValue('hiddenTabs', sorted(self.hidden_tabs))
        self.ui_settings.setValue('tabVisibilityConfigured', True)
        self.ui_settings.sync()
        self.apply_media_mode()
        QtCore.QTimer.singleShot(0, self.refresh_tab_visibility_menu)

    def show_all_tabs(self):
        self.hidden_tabs.clear()
        self.ui_settings.setValue('hiddenTabs', [])
        self.ui_settings.setValue('tabVisibilityConfigured', True)
        self.ui_settings.sync()
        self.apply_media_mode()
        QtCore.QTimer.singleShot(0, self.refresh_tab_visibility_menu)

    def hide_all_tabs(self):
        self.hidden_tabs = {str(self.tabs.widget(index).property('tabVisibilityKey')) for index in range(self.tabs.count())}
        self.ui_settings.setValue('hiddenTabs', sorted(self.hidden_tabs))
        self.ui_settings.setValue('tabVisibilityConfigured', True)
        self.ui_settings.sync()
        self.apply_media_mode()
        QtCore.QTimer.singleShot(0, self.refresh_tab_visibility_menu)

    def restore_tab_order(self):
        saved_order = self.ui_settings.value('tabOrder', [])
        if not isinstance(saved_order, (list, tuple)):
            saved_order = []
        keys = [str(self.tabs.widget(i).property('tabVisibilityKey')) for i in range(self.tabs.count())]
        desired_order = [str(key) for key in saved_order if str(key) in keys]
        desired_order += [key for key in keys if key not in desired_order]
        tab_bar = self.tabs.tabBar()
        for target, key in enumerate(desired_order):
            current = next((i for i in range(self.tabs.count()) if self.tabs.widget(i).property('tabVisibilityKey') == key), -1)
            if current >= 0 and current != target:
                tab_bar.moveTab(current, target)

    def persist_tab_order(self, *_):
        order = [str(self.tabs.widget(i).property('tabVisibilityKey')) for i in range(self.tabs.count())]
        self.ui_settings.setValue('tabOrder', order)
        self.ui_settings.sync()
        if hasattr(self, 'tab_visibility_menu'):
            QtCore.QTimer.singleShot(0, self.refresh_tab_visibility_menu)

    def set_ui_font_size(self, size):
        if size not in {12, 14, 16, 18}:
            return
        self.ui_font_size = size
        self.ui_settings.setValue('uiFontSize', size)
        self.ui_settings.sync()
        self.apply_theme()
        for font_size, action in self.font_size_actions.items():
            action.setChecked(font_size == size)

    def setup_system_tray(self):
        """Create the tray icon if the system tray is available.

        Safe to call again later: if the icon already exists it is simply
        shown again. Returns True when a tray icon exists afterwards.
        """
        if getattr(self, 'tray_icon', None) is not None:
            self.tray_icon.show()
            return True
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = None
            return False
        self.tray_menu = QtWidgets.QMenu(self)
        self.tray_open_action = self.tray_menu.addAction(self.translated('Öppna MediaForge'))
        self.tray_open_action.triggered.connect(self.show_from_system_tray)
        self.tray_update_action = self.tray_menu.addAction(self.translated('Sök efter uppdatering…'))
        self.tray_update_action.triggered.connect(self.check_release_update_from_tray)
        self.tray_minimize_action = self.tray_menu.addAction(self.translated('Minimera till systemfältet'))
        self.tray_minimize_action.triggered.connect(self.hide_to_system_tray)
        self.tray_menu.addSeparator()
        self.tray_quit_action = self.tray_menu.addAction(self.translated('Avsluta MediaForge'))
        self.tray_quit_action.triggered.connect(self.quit_from_system_tray)
        self.tray_icon = QtWidgets.QSystemTrayIcon(self.brand, self)
        self.tray_icon.setToolTip('MediaForge')
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(self.system_tray_activated)
        self.tray_icon.show()
        LOGGER.info('Systemfältsikon skapad')
        return True

    def start_tray_retry(self):
        """Keep trying to get a visible tray icon until one works.

        At login the tray (Explorer) may not be ready when the app starts,
        so availability is retried in the background for up to two minutes.
        As soon as a visible icon exists, a minimized startup window is
        moved to the tray.
        """
        self._tray_retry_attempts = 0
        self._tray_retry_active = True
        self._tray_retry_timer = QtCore.QTimer(self)
        self._tray_retry_timer.setInterval(5000)
        self._tray_retry_timer.timeout.connect(self.retry_system_tray)
        self.retry_system_tray()
        if self._tray_retry_active:
            self._tray_retry_timer.start()

    def retry_system_tray(self):
        icon = getattr(self, 'tray_icon', None)
        if icon is not None and icon.isVisible():
            self._stop_tray_retry()
            return
        self._tray_retry_attempts = getattr(self, '_tray_retry_attempts', 0) + 1
        if self._tray_retry_attempts > 24:
            LOGGER.warning('Systemfältsikon blev aldrig synlig; appen fortsätter i aktivitetsfältet')
            self._stop_tray_retry()
            return
        if icon is None:
            if not self.setup_system_tray():
                LOGGER.info('Systemfältet är inte tillgängligt ännu (försök %d av 24)', self._tray_retry_attempts)
                return
        else:
            icon.show()
        QtCore.QTimer.singleShot(500, self._confirm_tray_visible)

    def _confirm_tray_visible(self):
        icon = getattr(self, 'tray_icon', None)
        if icon is None or not icon.isVisible():
            # Safety: never leave the app invisible without a tray icon.
            if not self.isVisible() and not self.isMinimized():
                self.showMinimized()
            return
        self._stop_tray_retry()
        LOGGER.info('Systemfältsikon är synlig; startfönstret döljs i systemfältet')
        action = getattr(self, 'minimize_to_tray_action', None)
        if action is not None:
            action.setEnabled(True)
        # Only move a minimized/hidden startup window to the tray; never
        # hide a window the user is already using.
        if self.isMinimized() or not self.isVisible():
            self.hide_to_system_tray()

    def _stop_tray_retry(self):
        self._tray_retry_active = False
        timer = getattr(self, '_tray_retry_timer', None)
        if timer is not None:
            timer.stop()

    def show_from_system_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def hide_to_system_tray(self):
        if getattr(self, 'tray_icon', None):
            self.hide()
            self.tray_icon.show()
            LOGGER.info('Fönstret minimerades till systemfältet')

    def quit_application(self):
        self._force_close = True
        try:
            self.close()
        finally:
            self._force_close = False

    def quit_from_system_tray(self):
        self.quit_application()

    def change_minimize_to_tray(self, enabled):
        if enabled and not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.minimize_to_tray_action.blockSignals(True)
            self.minimize_to_tray_action.setChecked(False)
            self.minimize_to_tray_action.blockSignals(False)
            self.show_message('warning', 'Systemfältet saknas', 'Den här skrivbordsmiljön har inget tillgängligt systemfält.')
            return
        self.ui_settings.setValue('minimizeToTray', bool(enabled))
        self.ui_settings.sync()
        LOGGER.info('Minimize to system tray: %s', bool(enabled))

    def change_simple_mode(self, enabled):
        self.simple_mode = bool(enabled)
        self.ui_settings.setValue('simpleMode', self.simple_mode)
        self.ui_settings.sync()
        self.apply_media_mode()
        self.refresh_tab_visibility_menu()
        LOGGER.info('Simple workspace mode: %s', self.simple_mode)

    def changeEvent(self, event):
        super().changeEvent(event)
        settings = getattr(self, 'ui_settings', None)
        if (event.type() == QtCore.QEvent.Type.WindowStateChange and self.isMinimized()
                and getattr(self, 'tray_icon', None) and settings
                and settings.value('minimizeToTray', False, type=bool)):
            QtCore.QTimer.singleShot(0, self.hide_to_system_tray)

    def check_release_update_from_tray(self):
        self.show_from_system_tray()
        self.check_release_update()

    def system_tray_activated(self, reason):
        if reason in (QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
                      QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_from_system_tray()

    def require_app_output(self, path):
        candidate = Path(path).expanduser().resolve(strict=False)
        if not is_app_owned_path(candidate):
            self.show_message('warning', 'Output folder restricted', 'Utdata måste sparas under MediaForge-appens mapp.')
            return None
        return candidate

    def load_output_setting(self, key, default):
        default = Path(default)
        value = Path(str(self.ui_settings.value(key, str(default)))).expanduser()
        if not is_app_owned_path(value):
            return str(default)
        return str(value)

    def build_image_optimize_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'Bildoptimering')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Importera en hel mapp och skapa optimerade kopior. Originalen ändras aldrig.'))
        layout.addWidget(QtWidgets.QLabel('JPG kopieras utan omkodning för att bevara bildkvaliteten; PNG/TIFF optimeras förlustfritt och WEBP kodas förlustfritt.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.image_source = QtWidgets.QLineEdit(str(self.ui_settings.value('imageSourceFolder', '')))
        self.image_source.setPlaceholderText('Välj mapp med bilder…')
        self.image_source.setAcceptDrops(True)
        form.addWidget(QtWidgets.QLabel('Bildmapp'), 0, 0)
        form.addWidget(self.image_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.image_source, 'Välj bildmapp'))
        form.addWidget(choose_source, 0, 2)
        self.image_destination = QtWidgets.QLineEdit(self.load_output_setting('imageOutputFolder', OUTPUT_DIR / 'Images' / 'Optimized'))
        form.addWidget(QtWidgets.QLabel('Spara kopior i'), 1, 0)
        form.addWidget(self.image_destination, 1, 1)
        choose_dest = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_dest.clicked.connect(lambda: self.choose_directory(self.image_destination, 'Välj målmapp'))
        form.addWidget(choose_dest, 1, 2)
        self.image_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.image_recursive.setChecked(True)
        self.image_strip = QtWidgets.QCheckBox('Rensa EXIF/metadata (GPS, kameradata m.m.)')
        self.image_strip.setChecked(True)
        layout.addWidget(self.image_recursive)
        layout.addWidget(self.image_strip)
        layout.addWidget(QtWidgets.QLabel('OBS: För JPG bevaras den ursprungliga bildströmmen, så storleken minskar främst genom att metadata rensas. PNG/TIFF kan bli mindre genom förlustfri optimering.'))
        row = QtWidgets.QHBoxLayout()
        self.image_go = QtWidgets.QPushButton('⚡ Optimera bildmapp')
        self.image_go.clicked.connect(self.start_image_optimization)
        row.addWidget(self.image_go)
        self.image_stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.image_stop.setEnabled(False)
        self.image_stop.clicked.connect(self.cancel_image_optimization)
        row.addWidget(self.image_stop)
        layout.addLayout(row)
        self.image_progress = ProgressBar()
        layout.addWidget(self.image_progress)
        self.image_log = QtWidgets.QPlainTextEdit()
        self.image_log.setReadOnly(True)
        layout.addWidget(self.image_log, 1)

    def build_duplicate_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'both')
        self.tabs.addTab(tab, 'Dubblettfinnare')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Hitta identiska filer och videor med SHA-256 samt visuellt liknande bilder med perceptuell hash. Inga filer ändras under skanningen.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.duplicate_source = QtWidgets.QLineEdit(str(self.ui_settings.value('duplicateSourceFolder', '')))
        self.duplicate_source.setPlaceholderText('Välj mapp att skanna…')
        form.addWidget(QtWidgets.QLabel('Skanna mapp'), 0, 0)
        form.addWidget(self.duplicate_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.duplicate_source, 'Välj skanningsmapp'))
        form.addWidget(choose_source, 0, 2)
        options = QtWidgets.QHBoxLayout()
        self.duplicate_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.duplicate_recursive.setChecked(True)
        options.addWidget(self.duplicate_recursive)
        options.addWidget(QtWidgets.QLabel('Likhetströskel (0–20; lägre = striktare)'))
        self.duplicate_threshold = QtWidgets.QSpinBox()
        self.duplicate_threshold.setRange(0, 20)
        self.duplicate_threshold.setValue(int(self.ui_settings.value('duplicateThreshold', 6)))
        options.addWidget(self.duplicate_threshold)
        options.addStretch()
        layout.addLayout(options)
        layout.addWidget(QtWidgets.QLabel('Välj minst en fil att behålla i varje grupp. Omarkerade kopior flyttas till appens karantänmapp; inget raderas permanent.'))
        row = QtWidgets.QHBoxLayout()
        self.duplicate_scan_button = QtWidgets.QPushButton('🔍 Skanna efter dubbletter')
        self.duplicate_scan_button.clicked.connect(lambda: self.start_duplicate_scan())
        row.addWidget(self.duplicate_scan_button)
        self.duplicate_computer_scan_button = QtWidgets.QPushButton('Skanna datorn efter bild-/videodubbletter…')
        self.duplicate_computer_scan_button.clicked.connect(self.scan_computer_duplicates)
        row.addWidget(self.duplicate_computer_scan_button)
        self.duplicate_cancel_button = QtWidgets.QPushButton('Avbryt skanning')
        self.duplicate_cancel_button.setEnabled(False)
        self.duplicate_cancel_button.clicked.connect(self.cancel_duplicate_scan)
        row.addWidget(self.duplicate_cancel_button)
        self.duplicate_compare_button = QtWidgets.QPushButton('Jämför vald grupp…')
        self.duplicate_compare_button.setEnabled(False)
        self.duplicate_compare_button.clicked.connect(self.show_duplicate_comparison)
        row.addWidget(self.duplicate_compare_button)
        self.duplicate_move_button = QtWidgets.QPushButton('Flytta omarkerade till karantän…')
        self.duplicate_move_button.setEnabled(False)
        self.duplicate_move_button.clicked.connect(self.move_unselected_duplicates)
        row.addWidget(self.duplicate_move_button)
        self.duplicate_cancel_move_button = QtWidgets.QPushButton('Avbryt flytt')
        self.duplicate_cancel_move_button.setEnabled(False)
        self.duplicate_cancel_move_button.clicked.connect(self.cancel_duplicate_move)
        row.addWidget(self.duplicate_cancel_move_button)
        layout.addLayout(row)
        self.duplicate_progress = ProgressBar()
        layout.addWidget(self.duplicate_progress)
        self.duplicate_status = QtWidgets.QLabel('')
        layout.addWidget(self.duplicate_status)
        self.duplicate_table = QtWidgets.QTableWidget(0, 4)
        self.duplicate_table.setHorizontalHeaderLabels([self.translated(label) for label in ('Grupp', 'Behåll', 'Fil', 'Matchning')])
        self.duplicate_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.duplicate_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.duplicate_table.currentCellChanged.connect(self.duplicate_selection_changed)
        self.duplicate_table.itemDoubleClicked.connect(lambda _item: self.show_duplicate_comparison())
        self.duplicate_table.horizontalHeader().setSectionsMovable(True)
        self.duplicate_table.horizontalHeader().setStretchLastSection(True)
        self.duplicate_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.duplicate_table, 1)
        self.duplicate_log = QtWidgets.QPlainTextEdit()
        self.duplicate_log.setReadOnly(True)
        self.duplicate_log.setMaximumHeight(90)
        layout.addWidget(self.duplicate_log)
        self.duplicate_groups = []
        self.duplicate_scan_roots = []
        self.duplicate_scan_media_only = False

    def available_duplicate_scan_roots(self):
        if sys.platform == 'win32':
            roots = []
            try:
                drive_mask = __import__('ctypes').windll.kernel32.GetLogicalDrives()
            except (AttributeError, OSError):
                drive_mask = 0
            for index, letter in enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZ'):
                if drive_mask & (1 << index):
                    candidate = Path(f'{letter}:\\')
                    if candidate.is_dir():
                        roots.append(candidate)
            return roots
        root = Path('/')
        roots = [root] if root.is_dir() else [Path.home()]
        if sys.platform.startswith('linux'):
            for mount_root in (Path('/mnt'), Path('/media'), Path('/run/media')):
                if mount_root.is_dir():
                    roots.append(mount_root)
        return list(dict.fromkeys(roots))

    def scan_computer_duplicates(self):
        roots = self.available_duplicate_scan_roots()
        if not roots:
            self.show_message('warning', 'Dubblettfinnare', self.translated('Hittade inga tillgängliga diskar att skanna.'))
            return
        prompt = self.translated('Skanna alla tillgängliga diskar efter bild- och videofiler? Stora diskar kan ta lång tid. Skanningen läser filer men ändrar ingenting.')
        prompt += '\n\n' + self.translated('Tillgängliga rötter: {roots}').format(roots=', '.join(map(str, roots)))
        if QtWidgets.QMessageBox.question(
            self, self.translated('Skanna hela datorn'), prompt,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        ) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.start_duplicate_scan(roots=roots, media_only=True)

    def start_duplicate_scan(self, roots=None, media_only=False):
        if getattr(self, 'duplicate_scan_worker', None) and self.duplicate_scan_worker.isRunning():
            return
        if roots is None:
            if not self.duplicate_source.text().strip():
                self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig mapp att skanna.')
                return
            scan_roots = [Path(self.duplicate_source.text()).expanduser().resolve()]
        else:
            scan_roots = [Path(root).expanduser().resolve() for root in roots]
        scan_roots = list(dict.fromkeys(scan_roots))
        if not scan_roots or any(not root.is_dir() for root in scan_roots):
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig mapp att skanna.')
            return
        self.duplicate_scan_roots = scan_roots
        self.duplicate_scan_media_only = bool(media_only)
        if not media_only and len(scan_roots) == 1:
            self.ui_settings.setValue('duplicateSourceFolder', str(scan_roots[0]))
        self.duplicate_groups = []
        self.duplicate_table.setRowCount(0)
        self.duplicate_compare_button.setEnabled(False)
        self.duplicate_move_button.setEnabled(False)
        self.duplicate_scan_button.setEnabled(False)
        self.duplicate_computer_scan_button.setEnabled(False)
        self.duplicate_cancel_button.setEnabled(True)
        self.duplicate_progress.setValue(0)
        self.duplicate_status.setText(self.translated('Skannar filer…'))
        label = ', '.join(map(str, scan_roots))
        self.duplicate_log.appendPlainText(f'{self.translated("Skannar filer…")} {label}')
        worker_source = scan_roots if len(scan_roots) > 1 else scan_roots[0]
        self.duplicate_scan_worker = DuplicateScanWorker(
            worker_source, self.duplicate_recursive.isChecked(), self.duplicate_threshold.value(),
            media_only=media_only,
        )
        self.duplicate_scan_worker.message.connect(self.append_duplicate_message)
        self.duplicate_scan_worker.message.connect(self.record)
        self.duplicate_scan_worker.progress.connect(lambda done, total: (self.duplicate_progress.setMaximum(total), self.duplicate_progress.setValue(done)))
        self.duplicate_scan_worker.scan_completed.connect(self.duplicate_scan_finished)
        self.duplicate_scan_worker.start()

    def cancel_duplicate_scan(self):
        worker = getattr(self, 'duplicate_scan_worker', None)
        if worker and worker.isRunning():
            worker.cancelled = True
            self.duplicate_cancel_button.setEnabled(False)

    def duplicate_scan_finished(self, groups, cancelled):
        self.duplicate_scan_button.setEnabled(True)
        self.duplicate_computer_scan_button.setEnabled(True)
        self.duplicate_cancel_button.setEnabled(False)
        self.duplicate_table.setRowCount(0)
        if cancelled:
            self.duplicate_groups = []
            self.duplicate_compare_button.setEnabled(False)
            self.duplicate_status.setText(self.translated('Skanningen avbröts.'))
            self.duplicate_log.appendPlainText(self.translated('Skanningen avbröts.'))
            return
        self.duplicate_groups = groups
        row = 0
        for group_index, group in enumerate(groups):
            for member_index, path in enumerate(group['paths']):
                self.duplicate_table.insertRow(row)
                group_item = QtWidgets.QTableWidgetItem(str(group_index + 1))
                self.duplicate_table.setItem(row, 0, group_item)
                keep_item = QtWidgets.QTableWidgetItem('')
                keep_item.setFlags(keep_item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
                keep_item.setCheckState(QtCore.Qt.CheckState.Checked if member_index == 0 else QtCore.Qt.CheckState.Unchecked)
                self.duplicate_table.setItem(row, 1, keep_item)
                path_item = QtWidgets.QTableWidgetItem(str(path))
                path_item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
                path_item.setToolTip(str(path))
                self.duplicate_table.setItem(row, 2, path_item)
                self.duplicate_table.setItem(row, 3, QtWidgets.QTableWidgetItem(self.translated(group['kind'])))
                row += 1
        file_count = sum(len(group['paths']) for group in groups)
        self.duplicate_status.setText(self.translated('Hittade {groups} grupper med {files} filer.').format(groups=len(groups), files=file_count))
        self.duplicate_move_button.setEnabled(bool(groups))
        self.duplicate_compare_button.setEnabled(bool(groups))
        if groups:
            self.duplicate_table.setCurrentCell(0, 2)
            self.duplicate_log.appendPlainText(self.duplicate_status.text())
        else:
            self.duplicate_log.appendPlainText(self.translated('Inga dubbletter hittades.'))

    def duplicate_selection_changed(self, current_row, *_args):
        self.duplicate_compare_button.setEnabled(0 <= current_row < self.duplicate_table.rowCount())

    def show_duplicate_comparison(self):
        row = self.duplicate_table.currentRow()
        if row < 0 or not self.duplicate_groups:
            return
        group_index = int(self.duplicate_table.item(row, 0).text()) - 1
        group = self.duplicate_groups[group_index]
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Jämför dubbletter'))
        dialog.resize(980, 620)
        layout = QtWidgets.QVBoxLayout(dialog)
        heading = QtWidgets.QLabel(self.translated('Dubblettgrupp {group} · {count} filer').format(group=group_index + 1, count=len(group['paths'])))
        layout.addWidget(heading)
        layout.addWidget(QtWidgets.QLabel(self.translated('Jämför filerna; bildgrupper visas sida vid sida. Markera vilka filer du vill behålla. Omarkerade flyttas till karantän först efter separat bekräftelse.')))

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cards_panel = QtWidgets.QWidget()
        cards_layout = QtWidgets.QHBoxLayout(cards_panel)
        cards_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        cards = []
        for member_index, path in enumerate(group['paths']):
            table_row = next((candidate for candidate in range(self.duplicate_table.rowCount())
                if int(self.duplicate_table.item(candidate, 0).text()) == group_index + 1
                and Path(self.duplicate_table.item(candidate, 2).data(QtCore.Qt.ItemDataRole.UserRole)) == path), None)
            if table_row is None:
                continue
            card = QtWidgets.QFrame()
            card.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
            card.setMinimumWidth(250)
            card_layout = QtWidgets.QVBoxLayout(card)
            preview = FitImageLabel()
            preview.setFixedSize(224, 158)
            preview.setStyleSheet('background: #0b1220; border-radius: 6px;')
            dimensions = None
            try:
                if path.suffix.lower() in DuplicateScanWorker.IMAGE_EXTENSIONS:
                    qimage, dimensions = image_file_to_qimage(path, (448, 316))
                    preview.set_image(qimage)
                else:
                    preview.setText(self.translated('Ingen bildförhandsvisning för den här filtypen.'))
            except Exception as exc:
                preview.setText(f"{self.translated('Förhandsvisning kunde inte läsas:')} {exc}")
            card_layout.addWidget(preview, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
            name = QtWidgets.QLabel(path.name)
            name.setWordWrap(True)
            name.setToolTip(str(path))
            card_layout.addWidget(name)
            try:
                info = path.stat()
                date = datetime.fromtimestamp(info.st_mtime).strftime('%Y-%m-%d %H:%M')
                if dimensions:
                    details = self.translated('{width} × {height} · {size} byte · ändrad {date}').format(width=dimensions[0], height=dimensions[1], size=f'{info.st_size:,}', date=date)
                else:
                    details = self.translated('{size} byte · ändrad {date}').format(size=f'{info.st_size:,}', date=date)
            except OSError:
                details = str(path.parent)
            detail_label = QtWidgets.QLabel(details)
            detail_label.setWordWrap(True)
            detail_label.setToolTip(str(path))
            card_layout.addWidget(detail_label)
            keep = QtWidgets.QCheckBox(self.translated('Behåll den här filen'))
            keep.setChecked(self.duplicate_table.item(table_row, 1).checkState() == QtCore.Qt.CheckState.Checked)
            keep.toggled.connect(lambda checked, target=table_row: self.duplicate_table.item(target, 1).setCheckState(QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked))
            card_layout.addWidget(keep)
            keep_only = QtWidgets.QPushButton(self.translated('Behåll bara denna'))
            card_layout.addWidget(keep_only)
            cards_layout.addWidget(card)
            cards.append((table_row, keep))

        def set_kept_members(member_indices):
            for member_index, (table_row, checkbox) in enumerate(cards):
                keep = member_index in member_indices
                blocker = QtCore.QSignalBlocker(checkbox)
                checkbox.setChecked(keep)
                del blocker
                item = self.duplicate_table.item(table_row, 1)
                item.setCheckState(QtCore.Qt.CheckState.Checked if keep else QtCore.Qt.CheckState.Unchecked)

        for member_index, (_, _checkbox) in enumerate(cards):
            card = cards_layout.itemAt(member_index).widget()
            keep_only = card.findChild(QtWidgets.QPushButton)
            keep_only.clicked.connect(lambda _checked=False, selected=member_index: set_kept_members({selected}))

        scroll.setWidget(cards_panel)
        layout.addWidget(scroll, 1)
        actions = QtWidgets.QHBoxLayout()
        keep_all = QtWidgets.QPushButton(self.translated('Behåll alla i gruppen'))
        keep_all.clicked.connect(lambda: set_kept_members(set(range(len(cards)))))
        actions.addWidget(keep_all)
        actions.addStretch()
        close = QtWidgets.QPushButton(self.translated('Klar'))
        close.clicked.connect(dialog.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
        dialog.exec()

    def move_unselected_duplicates(self):
        keep_by_group = {}
        remove = []
        remove_hashes = {}
        for row in range(self.duplicate_table.rowCount()):
            group_index = int(self.duplicate_table.item(row, 0).text()) - 1
            keep = self.duplicate_table.item(row, 1).checkState() == QtCore.Qt.CheckState.Checked
            keep_by_group[group_index] = keep_by_group.get(group_index, False) or keep
            if not keep:
                path = Path(self.duplicate_table.item(row, 2).data(QtCore.Qt.ItemDataRole.UserRole))
                remove.append(path)
                expected_hash = self.duplicate_groups[group_index].get('hashes', {}).get(str(path))
                if expected_hash:
                    remove_hashes[str(path)] = expected_hash
        if any(not keep_by_group.get(index, False) for index in range(len(self.duplicate_groups))):
            self.show_message('warning', 'Välj filer att behålla', 'Markera minst en fil att behålla i varje dubblettgrupp.')
            return
        if not remove:
            self.show_message('information', 'Inga filer valda', 'Avmarkera kopior som ska flyttas till karantän först.')
            return
        target = OUTPUT_DIR / 'Duplicates' / 'Quarantine' / datetime.now().strftime('%Y%m%d_%H%M%S')
        prompt = self.translated('Flytta {count} omarkerade filer till karantän under MediaForge_Data/Output/Duplicates? Filerna kan återställas manuellt därifrån.').format(count=len(remove))
        if QtWidgets.QMessageBox.question(self, self.translated('Bekräfta karantänflytt'), prompt,
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        source_roots = self.duplicate_scan_roots or [Path(self.duplicate_source.text()).expanduser().resolve()]
        self.duplicate_move_button.setEnabled(False)
        self.duplicate_scan_button.setEnabled(False)
        self.duplicate_computer_scan_button.setEnabled(False)
        self.duplicate_cancel_move_button.setEnabled(True)
        self.duplicate_progress.setValue(0)
        self.duplicate_move_worker = DuplicateQuarantineWorker(source_roots, remove, target, remove_hashes)
        self.duplicate_move_worker.message.connect(self.append_duplicate_message)
        self.duplicate_move_worker.message.connect(self.record)
        self.duplicate_move_worker.progress.connect(lambda done, total: (self.duplicate_progress.setMaximum(total), self.duplicate_progress.setValue(done)))
        self.duplicate_move_worker.completed.connect(self.duplicate_move_finished)
        self.duplicate_move_worker.start()

    def cancel_duplicate_move(self):
        worker = getattr(self, 'duplicate_move_worker', None)
        if worker and worker.isRunning():
            worker.cancel()
            self.duplicate_cancel_move_button.setEnabled(False)

    def duplicate_move_finished(self, moved, failed):
        self.duplicate_cancel_move_button.setEnabled(False)
        self.duplicate_scan_button.setEnabled(True)
        self.duplicate_computer_scan_button.setEnabled(True)
        self.duplicate_move_button.setEnabled(False)
        text = self.translated('Flytt till karantän klar: {moved} flyttade, {failed} fel.').format(moved=moved, failed=failed)
        self.duplicate_status.setText(text)
        self.duplicate_log.appendPlainText(text)
        if moved:
            roots = list(self.duplicate_scan_roots)
            media_only = self.duplicate_scan_media_only
            QtCore.QTimer.singleShot(150, lambda: self.start_duplicate_scan(roots=roots, media_only=media_only))

    def apply_image_preset(self, _index=None):
        preset = self.image_preset_combo.currentData()
        profiles = {
            'web': (True, 0, 48, 48, 40, False),
            'social': (True, 1, 62, 58, 52, False),
            'archive': (False, 0, 65, 55, 45, True),
        }
        profile = profiles.get(preset)
        if profile is None:
            return
        self._applying_image_preset = True
        try:
            enhance, scale_index, sharp, color, clarity, keep_exif = profile
            self.enhance_box.setChecked(enhance)
            self.factor.setCurrentIndex(scale_index)
            self.sliders['Skärpa'].setValue(sharp)
            self.sliders['Färgstyrka'].setValue(color)
            self.sliders['Klarhet/kontrast'].setValue(clarity)
            self.keep_exif.setChecked(keep_exif)
        finally:
            self._applying_image_preset = False
        LOGGER.info('Image enhancement preset selected: %s', preset)

    def mark_image_preset_manual(self, *_args):
        if not getattr(self, '_applying_image_preset', False) and hasattr(self, 'image_preset_combo'):
            manual_index = self.image_preset_combo.findData('manual')
            if manual_index >= 0 and self.image_preset_combo.currentIndex() != manual_index:
                self.image_preset_combo.blockSignals(True)
                self.image_preset_combo.setCurrentIndex(manual_index)
                self.image_preset_combo.blockSignals(False)

    def apply_video_preset(self, _index=None):
        preset = self.video_preset_combo.currentData()
        profiles = {
            'web': (2, 26),
            'social': (1, 22),
            'archive': (0, 18),
        }
        profile = profiles.get(preset)
        if profile is None:
            return
        self._applying_video_preset = True
        try:
            size_index, crf = profile
            self.video_size.setCurrentIndex(size_index)
            self.video_crf.setValue(crf)
        finally:
            self._applying_video_preset = False
        LOGGER.info('Video conversion preset selected: %s', preset)

    def mark_video_preset_manual(self, *_args):
        if not getattr(self, '_applying_video_preset', False) and hasattr(self, 'video_preset_combo'):
            manual_index = self.video_preset_combo.findData('manual')
            if manual_index >= 0 and self.video_preset_combo.currentIndex() != manual_index:
                self.video_preset_combo.blockSignals(True)
                self.video_preset_combo.setCurrentIndex(manual_index)
                self.video_preset_combo.blockSignals(False)

    def build_video_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Videokonvertering')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Konvertera en mapp med videor till MP4/H.264 med FFmpeg. Källfilerna lämnas orörda.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.video_source = QtWidgets.QLineEdit(str(self.ui_settings.value('videoSourceFolder', '')))
        self.video_source.setPlaceholderText('Välj mapp med videor…')
        form.addWidget(QtWidgets.QLabel('Videomapp'), 0, 0)
        form.addWidget(self.video_source, 0, 1)
        source_button = QtWidgets.QPushButton('📁 Välj mapp…')
        source_button.clicked.connect(lambda: self.choose_directory(self.video_source, 'Välj videomapp'))
        form.addWidget(source_button, 0, 2)
        self.video_destination = QtWidgets.QLineEdit(self.load_output_setting('videoOutputFolder', OUTPUT_DIR / 'Videos' / 'Converted'))
        form.addWidget(QtWidgets.QLabel('Spara kopior i'), 1, 0)
        form.addWidget(self.video_destination, 1, 1)
        destination_button = QtWidgets.QPushButton('📁 Välj mapp…')
        destination_button.clicked.connect(lambda: self.choose_directory(self.video_destination, 'Välj målmapp'))
        form.addWidget(destination_button, 1, 2)
        self.video_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.video_recursive.setChecked(True)
        layout.addWidget(self.video_recursive)
        preset_row = QtWidgets.QHBoxLayout()
        self.video_preset_label = QtWidgets.QLabel('Snabbinställning:')
        preset_row.addWidget(self.video_preset_label)
        self.video_preset_combo = QtWidgets.QComboBox()
        self.video_preset_combo.addItem('Manuell (anpassa själv)', 'manual')
        self.video_preset_combo.addItem('Webb · mindre fil', 'web')
        self.video_preset_combo.addItem('Sociala medier · 1080p', 'social')
        self.video_preset_combo.addItem('Arkiv · full upplösning', 'archive')
        self.video_preset_label.setBuddy(self.video_preset_combo)
        self.video_preset_combo.setToolTip('Välj en videoförinställning och justera sedan inställningarna vid behov.')
        self.video_preset_combo.setAccessibleDescription('Välj en videoförinställning och justera sedan inställningarna vid behov.')
        self.video_preset_combo.currentIndexChanged.connect(self.apply_video_preset)
        preset_row.addWidget(self.video_preset_combo)
        preset_row.addStretch()
        layout.addLayout(preset_row)
        options = QtWidgets.QHBoxLayout()
        options.addWidget(QtWidgets.QLabel('Högsta upplösning'))
        self.video_size = QtWidgets.QComboBox()
        self.video_size.addItems(['Behåll originalstorlek', '1080p', '720p'])
        options.addWidget(self.video_size)
        options.addWidget(QtWidgets.QLabel('Kvalitet (CRF; lägre = bättre/större)'))
        self.video_crf = QtWidgets.QSpinBox()
        self.video_crf.setRange(18, 28)
        self.video_crf.setValue(22)
        self._applying_video_preset = False
        self.video_size.currentIndexChanged.connect(self.mark_video_preset_manual)
        self.video_crf.valueChanged.connect(self.mark_video_preset_manual)
        options.addWidget(self.video_crf)
        layout.addLayout(options)
        layout.addWidget(QtWidgets.QLabel('Kräver FFmpeg i PATH. Kodning använder H.264/AAC och kan minska filstorlek, men är en omkodning med viss kvalitetsförlust.'))
        row = QtWidgets.QHBoxLayout()
        self.video_go = QtWidgets.QPushButton('🔄 Konvertera videomapp till MP4')
        self.video_go.clicked.connect(self.start_video_conversion)
        row.addWidget(self.video_go)
        self.video_stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.video_stop.setEnabled(False)
        self.video_stop.clicked.connect(self.cancel_video_conversion)
        row.addWidget(self.video_stop)
        layout.addLayout(row)
        self.video_progress = ProgressBar()
        layout.addWidget(self.video_progress)
        self.video_log = QtWidgets.QPlainTextEdit()
        self.video_log.setReadOnly(True)
        layout.addWidget(self.video_log, 1)

    def build_slideshow_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'Bildspel → MP4')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Välj bilder, dra dem till önskad ordning och skapa ett MP4-bildspel med valfri övergång och musik. Bilder beskärs inte; olika bildformat får svarta kanter.'))

        list_heading = QtWidgets.QLabel('Valda bilder (dra för att ändra ordning)')
        layout.addWidget(list_heading)
        self.slideshow_image_list = QtWidgets.QListWidget()
        self.slideshow_image_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.slideshow_image_list.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
        self.slideshow_image_list.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)
        self.slideshow_image_list.setMinimumHeight(150)
        layout.addWidget(self.slideshow_image_list)
        image_buttons = QtWidgets.QHBoxLayout()
        self.slideshow_add_button = QtWidgets.QPushButton('Välj bilder…')
        self.slideshow_add_button.clicked.connect(self.add_slideshow_images)
        image_buttons.addWidget(self.slideshow_add_button)
        self.slideshow_remove_button = QtWidgets.QPushButton('Ta bort valda')
        self.slideshow_remove_button.clicked.connect(self.remove_slideshow_images)
        image_buttons.addWidget(self.slideshow_remove_button)
        self.slideshow_clear_button = QtWidgets.QPushButton('Rensa lista')
        self.slideshow_clear_button.clicked.connect(self.slideshow_image_list.clear)
        image_buttons.addWidget(self.slideshow_clear_button)
        image_buttons.addStretch()
        layout.addLayout(image_buttons)

        options = QtWidgets.QHBoxLayout()
        options.addWidget(QtWidgets.QLabel('Bildlängd (sekunder)'))
        self.slideshow_duration = QtWidgets.QSpinBox()
        self.slideshow_duration.setRange(2, 30)
        self.slideshow_duration.setValue(int(self.ui_settings.value('slideshowDuration', 5)))
        self.slideshow_duration.setSuffix(' s')
        options.addWidget(self.slideshow_duration)
        options.addWidget(QtWidgets.QLabel('Övergång'))
        self.slideshow_transition = QtWidgets.QComboBox()
        self.slideshow_transition.addItem('Ingen övergång', 'none')
        self.slideshow_transition.addItem('Tona', 'fade')
        self.slideshow_transition.addItem('Svep vänster', 'wipeleft')
        self.slideshow_transition.addItem('Skjut vänster', 'slideleft')
        self.slideshow_transition.setCurrentIndex(max(0, min(int(self.ui_settings.value('slideshowTransition', 1)), self.slideshow_transition.count() - 1)))
        options.addWidget(self.slideshow_transition)
        options.addWidget(QtWidgets.QLabel('Övergångstid (sekunder)'))
        self.slideshow_transition_duration = QtWidgets.QDoubleSpinBox()
        self.slideshow_transition_duration.setRange(0.1, 1.5)
        self.slideshow_transition_duration.setSingleStep(0.1)
        self.slideshow_transition_duration.setDecimals(1)
        self.slideshow_transition_duration.setValue(float(self.ui_settings.value('slideshowTransitionDuration', 0.7)))
        self.slideshow_transition_duration.setSuffix(' s')
        options.addWidget(self.slideshow_transition_duration)
        options.addWidget(QtWidgets.QLabel('Videostorlek'))
        self.slideshow_size = QtWidgets.QComboBox()
        self.slideshow_size.addItem('Full HD · 1920 × 1080', (1920, 1080))
        self.slideshow_size.addItem('HD · 1280 × 720', (1280, 720))
        self.slideshow_size.addItem('Kvadrat · 1080 × 1080', (1080, 1080))
        self.slideshow_size.setCurrentIndex(max(0, min(int(self.ui_settings.value('slideshowSize', 0)), self.slideshow_size.count() - 1)))
        options.addWidget(self.slideshow_size)
        options.addStretch()
        layout.addLayout(options)

        music_row = QtWidgets.QHBoxLayout()
        music_row.addWidget(QtWidgets.QLabel('Musik (valfritt)'))
        self.slideshow_music = QtWidgets.QLineEdit(str(self.ui_settings.value('slideshowMusic', '')))
        self.slideshow_music.setPlaceholderText('Välj en ljudfil…')
        music_row.addWidget(self.slideshow_music, 1)
        music_button = QtWidgets.QPushButton('Välj musik…')
        music_button.clicked.connect(self.choose_slideshow_music)
        music_row.addWidget(music_button)
        clear_music = QtWidgets.QPushButton('Rensa')
        clear_music.clicked.connect(self.slideshow_music.clear)
        music_row.addWidget(clear_music)
        layout.addLayout(music_row)

        output_row = QtWidgets.QHBoxLayout()
        output_row.addWidget(QtWidgets.QLabel('Utdatafil (MP4)'))
        default_output = OUTPUT_DIR / 'Slideshows' / 'slideshow.mp4'
        self.slideshow_output = QtWidgets.QLineEdit(str(self.ui_settings.value('slideshowOutput', default_output)))
        output_row.addWidget(self.slideshow_output, 1)
        output_button = QtWidgets.QPushButton('💾 Spara som…')
        output_button.clicked.connect(self.choose_slideshow_output)
        output_row.addWidget(output_button)
        layout.addLayout(output_row)
        layout.addWidget(QtWidgets.QLabel('Kräver FFmpeg. HEIC/HEIF/AVIF kräver pillow-heif. Musik loopas vid behov och kapas till videons längd. Exporten kodas som H.264/AAC; originalbilder och musik ändras inte.'))

        action_row = QtWidgets.QHBoxLayout()
        self.slideshow_go = QtWidgets.QPushButton('🎞️ Skapa bildspel')
        self.slideshow_go.clicked.connect(self.start_slideshow)
        action_row.addWidget(self.slideshow_go)
        self.slideshow_cancel_button = QtWidgets.QPushButton('⏹ Avbryt')
        self.slideshow_cancel_button.setEnabled(False)
        self.slideshow_cancel_button.clicked.connect(self.cancel_slideshow)
        action_row.addWidget(self.slideshow_cancel_button)
        action_row.addStretch()
        layout.addLayout(action_row)
        self.slideshow_progress = ProgressBar()
        layout.addWidget(self.slideshow_progress)
        self.slideshow_log = QtWidgets.QPlainTextEdit()
        self.slideshow_log.setReadOnly(True)
        layout.addWidget(self.slideshow_log, 1)
        self.slideshow_worker = None
        saved_images = self.ui_settings.value('slideshowImages', [])
        if isinstance(saved_images, str):
            saved_images = [saved_images]
        for image_path in saved_images or []:
            if Path(str(image_path)).is_file():
                self._append_slideshow_image(str(image_path))

    def _append_slideshow_image(self, path):
        path = str(Path(path).expanduser().resolve())
        if any(self.slideshow_image_list.item(index).data(QtCore.Qt.ItemDataRole.UserRole) == path for index in range(self.slideshow_image_list.count())):
            return
        item = QtWidgets.QListWidgetItem(Path(path).name)
        item.setData(QtCore.Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        self.slideshow_image_list.addItem(item)

    def add_slideshow_images(self):
        image_filter = 'Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.gif *.heic *.heif *.avif)'
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, self.translated('Välj bilder…'), str(Path.home()), image_filter)
        for path in paths:
            self._append_slideshow_image(path)

    def remove_slideshow_images(self):
        for item in self.slideshow_image_list.selectedItems():
            self.slideshow_image_list.takeItem(self.slideshow_image_list.row(item))

    def choose_slideshow_music(self):
        audio_filter = 'Audio files (' + ' '.join('*' + extension for extension in sorted(AUDIO_FILE_EXTENSIONS)) + ')'
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, self.translated('Välj musik…'), self.slideshow_music.text() or str(Path.home()), audio_filter)
        if path:
            self.slideshow_music.setText(path)

    def choose_slideshow_output(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, self.translated('Spara bildspel'), self.slideshow_output.text(), 'MP4 video (*.mp4)')
        if path:
            output = Path(path)
            if output.suffix.lower() != '.mp4':
                output = output.with_suffix('.mp4')
            self.slideshow_output.setText(str(output))

    def update_slideshow_progress(self, done, total):
        if total <= 0:
            self.slideshow_progress.setRange(0, 0)
        else:
            self.slideshow_progress.setRange(0, total)
            self.slideshow_progress.setValue(done)

    def start_slideshow(self):
        images = [self.slideshow_image_list.item(index).data(QtCore.Qt.ItemDataRole.UserRole) for index in range(self.slideshow_image_list.count())]
        if not images:
            self.show_message('warning', 'Inga bilder valda', 'Välj minst en bild till bildspelet.')
            return
        if any(not Path(path).is_file() for path in images):
            self.show_message('warning', 'Ogiltig bildfil', 'En eller flera valda bildfiler kan inte hittas.')
            return
        raw_output = Path(self.slideshow_output.text()).expanduser()
        if raw_output.suffix.lower() != '.mp4':
            self.show_message('warning', 'Ogiltig utdatafil', 'Välj ett filnamn som slutar på .mp4.')
            return
        output = self.require_app_output(raw_output)
        if output is None:
            return
        music_text = self.slideshow_music.text().strip()
        music = Path(music_text).expanduser().resolve() if music_text else None
        if music and (not music.is_file() or music.suffix.lower() not in AUDIO_FILE_EXTENSIONS):
            self.show_message('warning', 'Ogiltig musikfil', 'Välj en giltig ljudfil eller rensa musikfältet.')
            return
        if output.exists():
            reply = QtWidgets.QMessageBox.question(
                self, self.translated('Bekräfta ersättning'), self.translated('Filen finns redan. Vill du ersätta den när det nya bildspelet är klart?'),
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if reply != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        if self.slideshow_worker and self.slideshow_worker.isRunning():
            return
        size = self.slideshow_size.currentData()
        transition = self.slideshow_transition.currentData()
        self.ui_settings.setValue('slideshowImages', images)
        self.ui_settings.setValue('slideshowMusic', music_text)
        self.ui_settings.setValue('slideshowOutput', str(output))
        self.ui_settings.setValue('slideshowDuration', self.slideshow_duration.value())
        self.ui_settings.setValue('slideshowTransition', self.slideshow_transition.currentIndex())
        self.ui_settings.setValue('slideshowTransitionDuration', self.slideshow_transition_duration.value())
        self.ui_settings.setValue('slideshowSize', self.slideshow_size.currentIndex())
        self.ui_settings.sync()
        self.slideshow_worker = SlideshowWorker(
            images, output, music, self.slideshow_duration.value(), transition,
            self.slideshow_transition_duration.value(), size,
        )
        self.slideshow_worker.message.connect(self.append_slideshow_message)
        self.slideshow_worker.message.connect(self.record)
        self.slideshow_worker.progress.connect(self.update_slideshow_progress)
        self.slideshow_worker.completed.connect(self.slideshow_finished)
        self.slideshow_go.setEnabled(False)
        self.slideshow_cancel_button.setEnabled(True)
        self.slideshow_progress.setRange(0, len(images))
        self.slideshow_progress.setValue(0)
        self.slideshow_log.appendPlainText(f'Skapa bildspel med {len(images)} bilder → {output}')
        self.slideshow_worker.start()

    def cancel_slideshow(self):
        worker = getattr(self, 'slideshow_worker', None)
        if worker:
            worker.cancel()
        self.slideshow_cancel_button.setEnabled(False)

    def slideshow_finished(self):
        self.slideshow_go.setEnabled(True)
        self.slideshow_cancel_button.setEnabled(False)
        if self.slideshow_progress.maximum() == 0:
            self.slideshow_progress.setRange(0, 1)
            self.slideshow_progress.setValue(1)

    def build_video_audio_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Ljud från video')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Extrahera ljud till MP3, WAV eller FLAC, eller skapa en videokopia där ljudspåren tas bort. Originalfilerna lämnas orörda.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.audio_source = QtWidgets.QLineEdit(str(self.ui_settings.value('audioSourceFolder', '')))
        self.audio_source.setPlaceholderText('Välj mapp med videor…')
        form.addWidget(QtWidgets.QLabel('Videomapp'), 0, 0)
        form.addWidget(self.audio_source, 0, 1)
        source_button = QtWidgets.QPushButton('📁 Välj mapp…')
        source_button.clicked.connect(lambda: self.choose_directory(self.audio_source, 'Välj videomapp'))
        form.addWidget(source_button, 0, 2)
        self.audio_destination = QtWidgets.QLineEdit(self.load_output_setting('audioOutputFolder', OUTPUT_DIR / 'Videos' / 'AudioTools'))
        form.addWidget(QtWidgets.QLabel('Spara nya filer i'), 1, 0)
        form.addWidget(self.audio_destination, 1, 1)
        destination_button = QtWidgets.QPushButton('📁 Välj mapp…')
        destination_button.clicked.connect(lambda: self.choose_directory(self.audio_destination, 'Välj målmapp'))
        form.addWidget(destination_button, 1, 2)
        self.audio_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.audio_recursive.setChecked(True)
        layout.addWidget(self.audio_recursive)
        options = QtWidgets.QHBoxLayout()
        options.addWidget(QtWidgets.QLabel('Ljudformat'))
        self.audio_format = QtWidgets.QComboBox()
        self.audio_format.addItems(['MP3', 'WAV', 'FLAC'])
        options.addWidget(self.audio_format)
        options.addStretch()
        layout.addLayout(options)
        layout.addWidget(QtWidgets.QLabel('Ljudextrahering konverterar ljudspåret till valt format. Borttagning kopierar videospåret utan omkodning och utan ljudspår. Kräver FFmpeg.'))
        row = QtWidgets.QHBoxLayout()
        self.audio_extract_button = QtWidgets.QPushButton('Extrahera ljud från videor')
        self.audio_extract_button.clicked.connect(lambda: self.start_video_audio('extract'))
        row.addWidget(self.audio_extract_button)
        self.audio_remove_button = QtWidgets.QPushButton('Ta bort ljudspår och spara videokopia')
        self.audio_remove_button.clicked.connect(lambda: self.start_video_audio('remove'))
        row.addWidget(self.audio_remove_button)
        self.audio_cancel_button = QtWidgets.QPushButton('⏹ Avbryt')
        self.audio_cancel_button.setEnabled(False)
        self.audio_cancel_button.clicked.connect(self.cancel_video_audio)
        row.addWidget(self.audio_cancel_button)
        layout.addLayout(row)
        self.audio_progress = ProgressBar()
        layout.addWidget(self.audio_progress)
        self.audio_log = QtWidgets.QPlainTextEdit()
        self.audio_log.setReadOnly(True)
        layout.addWidget(self.audio_log, 1)

    def start_video_audio(self, action):
        if not self.audio_source.text().strip():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig videomapp.')
            return
        source = Path(self.audio_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.audio_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig videomapp och en målmapp som inte innehåller källmappen och inte ligger inuti den.')
            return
        if getattr(self, 'audio_worker', None) and self.audio_worker.isRunning():
            return
        action_text = self.translated('Extraherar ljud från') if action == 'extract' else self.translated('Tar bort ljudspår från')
        self.audio_log.appendPlainText(f'{action_text} {source} → {destination}')
        audio_format = self.audio_format.currentText().lower()
        self.audio_worker = VideoAudioWorker(source, destination, self.audio_recursive.isChecked(), action, audio_format)
        self.audio_worker.message.connect(self.append_audio_message)
        self.audio_worker.message.connect(self.record)
        self.audio_worker.progress.connect(lambda done, total: (self.audio_progress.setMaximum(total), self.audio_progress.setValue(done)))
        self.audio_worker.completed.connect(self.video_audio_finished)
        self.audio_extract_button.setEnabled(False)
        self.audio_remove_button.setEnabled(False)
        self.audio_cancel_button.setEnabled(True)
        self.audio_progress.setValue(0)
        self.audio_worker.start()

    def cancel_video_audio(self):
        worker = getattr(self, 'audio_worker', None)
        if worker:
            worker.cancel()
        if hasattr(self, 'audio_cancel_button'):
            self.audio_cancel_button.setEnabled(False)

    def video_audio_finished(self):
        self.audio_extract_button.setEnabled(True)
        self.audio_remove_button.setEnabled(True)
        self.audio_cancel_button.setEnabled(False)

    def start_video_conversion(self):
        source = Path(self.video_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.video_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig videomapp och en separat målmapp utanför källmappen.')
            return
        sizes = [None, (1920, 1080), (1280, 720)]
        self.video_worker = VideoConvertWorker(source, destination, self.video_recursive.isChecked(), self.video_crf.value(), sizes[self.video_size.currentIndex()])
        self.video_worker.message.connect(self.append_video_message)
        self.video_worker.message.connect(self.record)
        self.video_worker.progress.connect(lambda done, total: (self.video_progress.setMaximum(total), self.video_progress.setValue(done)))
        self.video_worker.completed.connect(lambda: (self.video_go.setEnabled(True), self.video_stop.setEnabled(False)))
        self.video_go.setEnabled(False)
        self.video_stop.setEnabled(True)
        self.video_progress.setValue(0)
        self.video_log.appendPlainText(f'Konverterar videor i {source} → {destination}')
        self.video_worker.start()

    def cancel_video_conversion(self):
        if getattr(self, 'video_worker', None):
            self.video_worker.cancel()
            self.video_stop.setEnabled(False)

    def build_color_profile_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'Färgprofiler')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Konvertera bilder mellan sRGB, Display P3 och Adobe RGB (1998). Inbäddade profiler används automatiskt; för omärkta bilder väljer du antagen källprofil.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.color_source = QtWidgets.QLineEdit(str(self.ui_settings.value('colorSourceFolder', '')))
        self.color_source.setPlaceholderText('Välj mapp med bilder…')
        form.addWidget(QtWidgets.QLabel('Bildmapp'), 0, 0)
        form.addWidget(self.color_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.color_source, 'Välj bildmapp'))
        form.addWidget(choose_source, 0, 2)
        self.color_destination = QtWidgets.QLineEdit(self.load_output_setting('colorOutputFolder', OUTPUT_DIR / 'Images' / 'ColorProfiles'))
        form.addWidget(QtWidgets.QLabel('Spara kopior i'), 1, 0)
        form.addWidget(self.color_destination, 1, 1)
        choose_destination = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_destination.clicked.connect(lambda: self.choose_directory(self.color_destination, 'Välj målmapp'))
        form.addWidget(choose_destination, 1, 2)
        self.color_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.color_recursive.setChecked(True)
        layout.addWidget(self.color_recursive)
        options = QtWidgets.QHBoxLayout()
        options.addWidget(QtWidgets.QLabel('Antagen profil för bilder utan inbäddad profil'))
        self.color_source_profile = QtWidgets.QComboBox()
        self.color_source_profile.addItems(list(IMAGE_COLOR_PROFILES))
        options.addWidget(self.color_source_profile)
        options.addWidget(QtWidgets.QLabel('Konvertera till'))
        self.color_target_profile = QtWidgets.QComboBox()
        self.color_target_profile.addItems(list(IMAGE_COLOR_PROFILES))
        self.color_target_profile.setCurrentIndex(0)
        options.addWidget(self.color_target_profile)
        layout.addLayout(options)
        layout.addWidget(QtWidgets.QLabel('Bilder sparas i samma filformat. Qt måste ha stöd för bildformatet. Konvertering kan ändra pixelvärden och metadata kanske inte följer med; originalfilerna behålls.'))
        buttons = QtWidgets.QHBoxLayout()
        self.color_go = QtWidgets.QPushButton('🎨 Konvertera färgprofiler')
        self.color_go.clicked.connect(self.start_color_conversion)
        buttons.addWidget(self.color_go)
        self.color_cancel = QtWidgets.QPushButton('⏹ Avbryt')
        self.color_cancel.setEnabled(False)
        self.color_cancel.clicked.connect(self.cancel_color_conversion)
        buttons.addWidget(self.color_cancel)
        layout.addLayout(buttons)
        self.color_progress = ProgressBar()
        layout.addWidget(self.color_progress)
        self.color_log = QtWidgets.QPlainTextEdit()
        self.color_log.setReadOnly(True)
        layout.addWidget(self.color_log, 1)

    def start_color_conversion(self):
        if not self.color_source.text().strip():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig bildmapp.')
            return
        source = Path(self.color_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.color_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig bildmapp och en målmapp som är skild från källmappen.')
            return
        self.color_worker = ColorProfileWorker(source, destination, self.color_recursive.isChecked(), self.color_source_profile.currentText(), self.color_target_profile.currentText())
        self.color_worker.message.connect(self.append_color_message)
        self.color_worker.message.connect(self.record)
        self.color_worker.progress.connect(lambda done, total: (self.color_progress.setMaximum(total), self.color_progress.setValue(done)))
        self.color_worker.completed.connect(self.color_conversion_finished)
        self.color_go.setEnabled(False)
        self.color_cancel.setEnabled(True)
        self.color_progress.setValue(0)
        self.color_log.appendPlainText(f'{source} → {destination}')
        self.color_worker.start()

    def cancel_color_conversion(self):
        worker = getattr(self, 'color_worker', None)
        if worker:
            worker.cancel()
        self.color_cancel.setEnabled(False)

    def color_conversion_finished(self):
        self.color_go.setEnabled(True)
        self.color_cancel.setEnabled(False)

    def build_video_stabilize_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Videostabilisering')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Stabilisera skakiga videor med FFmpeg deshake och spara H.264-kopior. Omkodning kan påverka kvalitet och tar tid; originalen ändras inte.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.stabilize_source = QtWidgets.QLineEdit(str(self.ui_settings.value('stabilizeSourceFolder', '')))
        self.stabilize_source.setPlaceholderText('Välj mapp med videor…')
        form.addWidget(QtWidgets.QLabel('Videomapp'), 0, 0)
        form.addWidget(self.stabilize_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.stabilize_source, 'Välj videomapp'))
        form.addWidget(choose_source, 0, 2)
        self.stabilize_destination = QtWidgets.QLineEdit(self.load_output_setting('stabilizeOutputFolder', OUTPUT_DIR / 'Videos' / 'Stabilized'))
        form.addWidget(QtWidgets.QLabel('Spara kopior i'), 1, 0)
        form.addWidget(self.stabilize_destination, 1, 1)
        choose_destination = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_destination.clicked.connect(lambda: self.choose_directory(self.stabilize_destination, 'Välj målmapp'))
        form.addWidget(choose_destination, 1, 2)
        self.stabilize_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.stabilize_recursive.setChecked(True)
        layout.addWidget(self.stabilize_recursive)
        options = QtWidgets.QHBoxLayout()
        options.addWidget(QtWidgets.QLabel('Styrka'))
        self.stabilize_strength = QtWidgets.QComboBox()
        for label, radius in [('Mild', 8), ('Normal', 16), ('Stark', 24)]:
            self.stabilize_strength.addItem(label, radius)
        options.addWidget(self.stabilize_strength)
        options.addStretch()
        layout.addLayout(options)
        row = QtWidgets.QHBoxLayout()
        self.stabilize_go = QtWidgets.QPushButton('🎥 Stabilisera videomapp')
        self.stabilize_go.clicked.connect(self.start_video_stabilization)
        row.addWidget(self.stabilize_go)
        self.stabilize_cancel = QtWidgets.QPushButton('⏹ Avbryt')
        self.stabilize_cancel.setEnabled(False)
        self.stabilize_cancel.clicked.connect(self.cancel_video_stabilization)
        row.addWidget(self.stabilize_cancel)
        layout.addLayout(row)
        self.stabilize_progress = ProgressBar()
        layout.addWidget(self.stabilize_progress)
        self.stabilize_log = QtWidgets.QPlainTextEdit()
        self.stabilize_log.setReadOnly(True)
        layout.addWidget(self.stabilize_log, 1)

    def start_video_stabilization(self):
        if not self.stabilize_source.text().strip():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig videomapp.')
            return
        source = Path(self.stabilize_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.stabilize_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig videomapp och en målmapp som är skild från källmappen.')
            return
        self.stabilize_worker = VideoStabilizeWorker(source, destination, self.stabilize_recursive.isChecked(), self.stabilize_strength.currentData())
        self.stabilize_worker.message.connect(self.append_stabilize_message)
        self.stabilize_worker.message.connect(self.record)
        self.stabilize_worker.progress.connect(lambda done, total: (self.stabilize_progress.setMaximum(total), self.stabilize_progress.setValue(done)))
        self.stabilize_worker.completed.connect(self.video_stabilization_finished)
        self.stabilize_go.setEnabled(False)
        self.stabilize_cancel.setEnabled(True)
        self.stabilize_progress.setValue(0)
        self.stabilize_log.appendPlainText(f'{source} → {destination}')
        self.stabilize_worker.start()

    def cancel_video_stabilization(self):
        worker = getattr(self, 'stabilize_worker', None)
        if worker:
            worker.cancel()
        self.stabilize_cancel.setEnabled(False)

    def video_stabilization_finished(self):
        self.stabilize_go.setEnabled(True)
        self.stabilize_cancel.setEnabled(False)

    def build_audio_cleanup_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Ljudförbättring')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Normalisera ljudstyrka med EBU-loudness-normalisering eller minska konstant bakgrundsbrus. Ljud bearbetas med FFmpeg; videospåret kopieras utan omkodning.'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.cleanup_source = QtWidgets.QLineEdit(str(self.ui_settings.value('cleanupSourceFolder', '')))
        self.cleanup_source.setPlaceholderText('Välj mapp med ljud eller video…')
        form.addWidget(QtWidgets.QLabel('Källmapp'), 0, 0)
        form.addWidget(self.cleanup_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.cleanup_source, 'Välj källmapp'))
        form.addWidget(choose_source, 0, 2)
        self.cleanup_destination = QtWidgets.QLineEdit(self.load_output_setting('cleanupOutputFolder', OUTPUT_DIR / 'Audio' / 'Processed'))
        form.addWidget(QtWidgets.QLabel('Spara bearbetade kopior i'), 1, 0)
        form.addWidget(self.cleanup_destination, 1, 1)
        choose_destination = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_destination.clicked.connect(lambda: self.choose_directory(self.cleanup_destination, 'Välj målmapp'))
        form.addWidget(choose_destination, 1, 2)
        self.cleanup_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.cleanup_recursive.setChecked(True)
        layout.addWidget(self.cleanup_recursive)
        layout.addWidget(QtWidgets.QLabel('Brusreducering kan påverka ljudkvaliteten. Resultat sparas som nya filer; originalen lämnas orörda.'))
        row = QtWidgets.QHBoxLayout()
        self.cleanup_normalize = QtWidgets.QPushButton('🔊 Normalisera ljudvolym')
        self.cleanup_normalize.clicked.connect(lambda: self.start_audio_cleanup('normalize'))
        row.addWidget(self.cleanup_normalize)
        self.cleanup_denoise = QtWidgets.QPushButton('Minska bakgrundsbrus')
        self.cleanup_denoise.clicked.connect(lambda: self.start_audio_cleanup('denoise'))
        row.addWidget(self.cleanup_denoise)
        self.cleanup_cancel = QtWidgets.QPushButton('⏹ Avbryt')
        self.cleanup_cancel.setEnabled(False)
        self.cleanup_cancel.clicked.connect(self.cancel_audio_cleanup)
        row.addWidget(self.cleanup_cancel)
        layout.addLayout(row)
        self.cleanup_progress = ProgressBar()
        layout.addWidget(self.cleanup_progress)
        self.cleanup_log = QtWidgets.QPlainTextEdit()
        self.cleanup_log.setReadOnly(True)
        layout.addWidget(self.cleanup_log, 1)

    def start_audio_cleanup(self, action):
        if not self.cleanup_source.text().strip():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig ljud- eller videomapp.')
            return
        source = Path(self.cleanup_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.cleanup_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig källmapp och en separat målmapp.')
            return
        self.cleanup_worker = AudioCleanupWorker(source, destination, self.cleanup_recursive.isChecked(), action)
        self.cleanup_worker.message.connect(self.append_cleanup_message)
        self.cleanup_worker.message.connect(self.record)
        self.cleanup_worker.progress.connect(lambda done, total: (self.cleanup_progress.setMaximum(total), self.cleanup_progress.setValue(done)))
        self.cleanup_worker.completed.connect(self.audio_cleanup_finished)
        self.cleanup_normalize.setEnabled(False)
        self.cleanup_denoise.setEnabled(False)
        self.cleanup_cancel.setEnabled(True)
        self.cleanup_progress.setValue(0)
        self.cleanup_log.appendPlainText(f'{source} → {destination}')
        self.cleanup_worker.start()

    def cancel_audio_cleanup(self):
        worker = getattr(self, 'cleanup_worker', None)
        if worker:
            worker.cancel()
        self.cleanup_cancel.setEnabled(False)

    def audio_cleanup_finished(self):
        self.cleanup_normalize.setEnabled(True)
        self.cleanup_denoise.setEnabled(True)
        self.cleanup_cancel.setEnabled(False)

    def build_codec_report_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Codec-rapport')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Läs teknisk information om ljud- och videofiler med ffprobe (installeras tillsammans med FFmpeg).'))
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.codec_source = QtWidgets.QLineEdit(str(self.ui_settings.value('codecSourceFolder', '')))
        self.codec_source.setPlaceholderText('Välj mapp med mediafiler…')
        form.addWidget(QtWidgets.QLabel('Källmapp'), 0, 0)
        form.addWidget(self.codec_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.codec_source, 'Välj källmapp'))
        form.addWidget(choose_source, 0, 2)
        self.codec_recursive = QtWidgets.QCheckBox('Ta med undermappar')
        self.codec_recursive.setChecked(True)
        layout.addWidget(self.codec_recursive)
        row = QtWidgets.QHBoxLayout()
        self.codec_scan = QtWidgets.QPushButton('📊 Skapa codec-rapport')
        self.codec_scan.clicked.connect(self.start_codec_report)
        row.addWidget(self.codec_scan)
        self.codec_cancel = QtWidgets.QPushButton('⏹ Avbryt')
        self.codec_cancel.setEnabled(False)
        self.codec_cancel.clicked.connect(self.cancel_codec_report)
        row.addWidget(self.codec_cancel)
        self.codec_export = QtWidgets.QPushButton('Exportera CSV…')
        self.codec_export.setEnabled(False)
        self.codec_export.clicked.connect(self.export_codec_report)
        row.addWidget(self.codec_export)
        layout.addLayout(row)
        self.codec_progress = ProgressBar()
        layout.addWidget(self.codec_progress)
        self.codec_log = QtWidgets.QPlainTextEdit()
        self.codec_log.setReadOnly(True)
        self.codec_log.setMaximumHeight(70)
        layout.addWidget(self.codec_log)
        headers = ('Fil', 'Container', 'Längd', 'Video-codec', 'Upplösning', 'Bildfrekvens', 'Video-bitrate', 'Ljud-codec', 'Ljudformat', 'Ljud-bitrate', 'Fel')
        self.codec_table = QtWidgets.QTableWidget(0, len(headers))
        self.codec_table.setHorizontalHeaderLabels([self.translated(header) for header in headers])
        self.codec_table.horizontalHeader().setSectionsMovable(True)
        self.codec_table.setAlternatingRowColors(True)
        self.codec_table.horizontalHeader().setMinimumSectionSize(95)
        self.codec_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.codec_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.codec_table, 1)
        self.codec_rows = []

    def start_codec_report(self):
        if not self.codec_source.text().strip():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig mapp att skanna.')
            return
        source = Path(self.codec_source.text()).expanduser().resolve()
        if not source.is_dir():
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig mapp att skanna.')
            return
        self.codec_rows = []
        self.codec_table.setSortingEnabled(False)
        self.codec_table.setRowCount(0)
        self.codec_export.setEnabled(False)
        self.codec_scan.setEnabled(False)
        self.codec_cancel.setEnabled(True)
        self.codec_progress.setValue(0)
        self.codec_worker = CodecReportWorker(source, self.codec_recursive.isChecked())
        self.codec_worker.message.connect(self.append_codec_message)
        self.codec_worker.message.connect(self.record)
        self.codec_worker.progress.connect(lambda done, total: (self.codec_progress.setMaximum(total), self.codec_progress.setValue(done)))
        self.codec_worker.report_ready.connect(self.codec_report_finished)
        self.codec_worker.start()

    def cancel_codec_report(self):
        worker = getattr(self, 'codec_worker', None)
        if worker:
            worker.cancel()
        self.codec_cancel.setEnabled(False)

    def codec_report_finished(self, rows):
        self.codec_rows = rows
        self.codec_scan.setEnabled(True)
        self.codec_cancel.setEnabled(False)
        self.codec_table.setSortingEnabled(False)
        self.codec_table.setRowCount(len(rows))
        headers = ('Fil', 'Container', 'Längd', 'Video-codec', 'Upplösning', 'Bildfrekvens', 'Video-bitrate', 'Ljud-codec', 'Ljudformat', 'Ljud-bitrate', 'Fel')
        for row_index, row in enumerate(rows):
            for column, key in enumerate(headers):
                item = QtWidgets.QTableWidgetItem(row.get(key, ''))
                item.setToolTip(row.get(key, ''))
                self.codec_table.setItem(row_index, column, item)
        self.codec_table.setSortingEnabled(True)
        self.codec_export.setEnabled(bool(rows))

    def export_codec_report(self):
        if not self.codec_rows:
            return
        default_path = OUTPUT_DIR / 'Reports' / 'media_codec_report.csv'
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, self.translated('Exportera codec-rapport'), str(default_path), 'CSV (*.csv)')
        if not path:
            return
        target = self.require_app_output(path)
        if target is None:
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('w', newline='', encoding='utf-8-sig') as stream:
                keys = list(self.codec_rows[0])
                localized_keys = [self.translated(key) for key in keys]
                writer = csv.DictWriter(stream, fieldnames=localized_keys)
                writer.writeheader()
                writer.writerows({self.translated(key): value for key, value in row.items()} for row in self.codec_rows)
            self.show_message('information', 'Export klar', f'CSV sparad: {target}')
        except Exception as exc:
            self.show_message('warning', 'Exportfel', str(exc))

    def build_music_dvd_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'video')
        self.tabs.addTab(tab, 'Skapa musik-DVD')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Samla musikfiler i en DVD-5-kompatibel mapp och skapa en ISO-avbildning om ett ISO-verktyg finns installerat.'))
        warning = QtWidgets.QLabel('Detta är en data-DVD med musikfiler – inte en DVD-Video för alla DVD-spelare. Välj/bränn ISO som skivavbildning, eller bränn mappen som data-DVD.')
        warning.setWordWrap(True)
        layout.addWidget(warning)
        form = QtWidgets.QGridLayout()
        layout.addLayout(form)
        self.music_source = QtWidgets.QLineEdit(str(self.ui_settings.value('musicSourceFolder', '')))
        self.music_source.setPlaceholderText('Välj mapp med musik…')
        form.addWidget(QtWidgets.QLabel('Musikmapp'), 0, 0)
        form.addWidget(self.music_source, 0, 1)
        choose_source = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_source.clicked.connect(lambda: self.choose_directory(self.music_source, 'Välj musikmapp'))
        form.addWidget(choose_source, 0, 2)
        self.music_destination = QtWidgets.QLineEdit(self.load_output_setting('musicOutputFolder', OUTPUT_DIR / 'MusicDVD'))
        form.addWidget(QtWidgets.QLabel('Utmatningsmapp'), 1, 0)
        form.addWidget(self.music_destination, 1, 1)
        choose_dest = QtWidgets.QPushButton('📁 Välj mapp…')
        choose_dest.clicked.connect(lambda: self.choose_directory(self.music_destination, 'Välj utmatningsmapp'))
        form.addWidget(choose_dest, 1, 2)
        self.music_recursive = QtWidgets.QCheckBox('Ta med undermappar (filer samlas i skivans rot)')
        self.music_recursive.setChecked(True)
        layout.addWidget(self.music_recursive)
        layout.addWidget(QtWidgets.QLabel('Stödjer MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WMA och AIFF. DVD-5 rymmer cirka 4,7 GB.'))
        row = QtWidgets.QHBoxLayout()
        self.music_go = QtWidgets.QPushButton('💿 Skapa musik-DVD')
        self.music_go.clicked.connect(self.start_music_dvd)
        row.addWidget(self.music_go)
        self.music_stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.music_stop.setEnabled(False)
        self.music_stop.clicked.connect(self.cancel_music_dvd)
        row.addWidget(self.music_stop)
        layout.addLayout(row)
        self.music_progress = ProgressBar()
        layout.addWidget(self.music_progress)
        self.music_log = QtWidgets.QPlainTextEdit()
        self.music_log.setReadOnly(True)
        layout.addWidget(self.music_log, 1)

    def choose_directory(self, field, title):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated(title), field.text() or str(Path.home()))
        if path:
            field.setText(path)

    def start_image_optimization(self):
        source = Path(self.image_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.image_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig bildmapp och en separat målmapp utanför källmappen.')
            return
        self.image_worker = ImageOptimizeWorker(source, destination, self.image_recursive.isChecked(), self.image_strip.isChecked())
        self.image_worker.message.connect(self.append_image_message)
        self.image_worker.message.connect(self.record)
        self.image_worker.progress.connect(lambda done, total: (self.image_progress.setMaximum(total), self.image_progress.setValue(done)))
        self.image_worker.completed.connect(lambda: (self.image_go.setEnabled(True), self.image_stop.setEnabled(False)))
        self.image_go.setEnabled(False)
        self.image_stop.setEnabled(True)
        self.image_progress.setValue(0)
        self.image_log.appendPlainText(f'Optimerar bilder i {source} → {destination}')
        self.image_worker.start()

    def cancel_image_optimization(self):
        if getattr(self, 'image_worker', None):
            self.image_worker.cancelled = True
            self.image_stop.setEnabled(False)

    def start_music_dvd(self):
        source = Path(self.music_source.text()).expanduser().resolve()
        destination = self.require_app_output(self.music_destination.text())
        if destination is None:
            return
        if not source.is_dir() or source == destination or source in destination.parents:
            self.show_message('warning', 'Ogiltig mapp', 'Välj en giltig musikmapp och en separat utmatningsmapp utanför källmappen.')
            return
        self.music_worker = MusicDVDWorker(source, destination, self.music_recursive.isChecked())
        self.music_worker.message.connect(self.append_music_message)
        self.music_worker.message.connect(self.record)
        self.music_worker.progress.connect(lambda done, total: (self.music_progress.setMaximum(total), self.music_progress.setValue(done)))
        self.music_worker.completed.connect(lambda: (self.music_go.setEnabled(True), self.music_stop.setEnabled(False)))
        self.music_go.setEnabled(False)
        self.music_stop.setEnabled(True)
        self.music_progress.setValue(0)
        self.music_log.appendPlainText(f'Samlar musik från {source} → {destination}')
        self.music_worker.start()

    def cancel_music_dvd(self):
        if getattr(self, 'music_worker', None):
            self.music_worker.cancelled = True
            self.music_stop.setEnabled(False)

    def build_log_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'both')
        self.tabs.addTab(tab, 'Aktivitetslogg')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Händelser från alla flikar sparas också automatiskt till en roterande loggfil.'))
        self.activity_log = QtWidgets.QPlainTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.document().setMaximumBlockCount(3000)
        layout.addWidget(self.activity_log)
        layout.addWidget(QtWidgets.QLabel(f'Loggfil: {LOG_FILE}'))
        layout.addWidget(QtWidgets.QLabel(f'Fellogg: {ERROR_LOG_FILE}'))
        open_errors = QtWidgets.QPushButton('Öppna fellogg')
        open_errors.clicked.connect(self.open_error_log)
        layout.addWidget(open_errors)
        clear_errors = QtWidgets.QPushButton(self.translated('Rensa åtgärdade fel…'))
        clear_errors.clicked.connect(self.clear_resolved_errors)
        layout.addWidget(clear_errors)
        export = QtWidgets.QPushButton('Exportera hela loggen…')
        export.clicked.connect(self.export_log)
        layout.addWidget(export)

    def clear_resolved_errors(self):
        answer = QtWidgets.QMessageBox.question(
            self, self.translated('Rensa felloggen'),
            self.translated('Har alla fel i felloggen åtgärdats? Hela felloggen rensas.'),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        # Serialize with the error handler so newly arriving records are not
        # interleaved with truncation. The user explicitly confirms ALL errors.
        file_handler = next((handler for handler in LOGGER.handlers
                             if isinstance(handler, logging.FileHandler)
                             and Path(handler.baseFilename) == ERROR_LOG_FILE), None)
        if file_handler is None:
            self.show_message('warning', 'Fel', 'Felloggen är inte tillgänglig.')
            return
        try:
            file_handler.acquire()
            try:
                file_handler.flush()
                with ERROR_LOG_FILE.open('w', encoding='utf-8'):
                    pass
            finally:
                file_handler.release()
            LOGGER.info('Felloggen rensades efter användarens bekräftelse')
        except OSError as exc:
            LOGGER.warning('Felloggen kunde inte rensas: %s', exc)
            self.show_message('warning', 'Fel', str(exc))

    def append_activity_log(self, text):
        if hasattr(self, 'activity_log'):
            self.activity_log.appendPlainText(self.localize_runtime_text(text))

    def error_next_step(self, text):
        message = text.casefold()
        if any(token in message for token in ('no space left', 'disk full', 'winerror 112', 'not enough space')):
            return 'Frigör diskutrymme eller välj en annan målmapp med mer ledigt utrymme och försök igen.'
        if any(token in message for token in ('permission denied', 'access is denied', 'winerror 5', 'winerror 32', 'operation not permitted', 'permissionerror', 'being used by another process')):
            return 'Stäng program som kan ha filen öppen, kontrollera skrivbehörighet och välj vid behov en annan målmapp.'
        if any(token in message for token in ('out of memory', 'not enough memory', 'winerror 1455', 'memoryerror')):
            return 'Stäng andra tunga program eller bearbeta färre filer åt gången och försök igen.'
        missing_tool = any(token in message for token in ('not found', 'saknas', 'not recognized as an internal', 'no such file', 'winerror 2', 'cannot find the file specified'))
        if ('ffmpeg' in message or 'ffprobe' in message) and missing_tool:
            return 'Kontrollera att FFmpeg/ffprobe finns installerat och är tillgängligt via PATH, eller välj dess mapp under Verktyg → Externa verktyg…'
        if any(token in message for token in ('no such file', 'file not found', 'winerror 2', 'cannot find the file specified', 'filen hittas inte', 'filen kunde inte hittas', 'filen finns inte', 'filen saknas', 'filen har flyttats', 'filen har tagits bort', 'filen kunde inte öppnas')):
            return 'Kontrollera att källfilen fortfarande finns och går att läsa; kör sedan om skanningen eller jobbet.'
        if any(token in message for token in ('invalid data found', 'unknown encoder', 'unknown decoder', 'codec not found', 'moov atom not found', 'unsupported codec')):
            return 'Kontrollera att filen inte är skadad och att formatet stöds; prova en annan fil eller uppdatera FFmpeg via systemets vanliga metod.'
        if any(token in message for token in ('timed out', 'timeout', 'urlopen error', 'connection error', 'http error 403', 'http error 429', 'network is unreachable')):
            return 'Kontrollera internetanslutningen och försök igen; servern kan också begränsa eller tillfälligt neka hämtningen.'
        if any(token in message for token in ('cannot identify image file', 'unidentifiedimageerror', 'truncated image', 'unsupported image format')):
            return 'Kontrollera att källfilens format stöds och att nödvändigt stöd för HEIC/HEIF/AVIF är tillgängligt.'
        if any(token in message for token in ('no module named', 'modulenotfounderror', 'importerror')):
            return 'Använd Verktyg → Kontrollera/installera Python-tillägg… och kontrollera felloggen om paketet fortfarande saknas.'
        if any(token in message for token in ('file exists', 'already exists', 'finns redan', 'fileexistserror')):
            return 'Välj en annan målfil eller målmapp, eller slå på ersättning om du avsiktligt vill skriva över en befintlig kopia.'
        if any(marker in message for marker in ('fel:', 'error:', 'bildfel', 'annonsfel', 'konverteringsfel', 'delvis', 'partial')):
            return 'Kontrollera källfilen och målmappen. Detaljer finns i Logs/errors.log om felet kvarstår.'
        return None

    def format_worker_message(self, text):
        formatted = self.localize_runtime_text(text)
        if 'Nästa steg:' in text or 'Next step:' in text:
            return formatted
        guidance = self.error_next_step(text)
        if guidance:
            formatted += f"\n  {self.translated('Nästa steg:')} {self.translated(guidance)}"
        return formatted

    def append_main_log(self, text):
        if hasattr(self, 'log'):
            self.log.show()
            self.log.appendPlainText(self.format_worker_message(text))
            self.log.ensureCursorVisible()

    def append_worker_message(self, target, text):
        target.appendPlainText(self.format_worker_message(text))

    @QtCore.pyqtSlot(str)
    def append_video_message(self, text):
        self.append_worker_message(self.video_log, text)

    @QtCore.pyqtSlot(str)
    def append_audio_message(self, text):
        self.append_worker_message(self.audio_log, text)

    @QtCore.pyqtSlot(str)
    def append_slideshow_message(self, text):
        self.append_worker_message(self.slideshow_log, text)

    @QtCore.pyqtSlot(str)
    def append_duplicate_message(self, text):
        self.append_worker_message(self.duplicate_log, text)

    @QtCore.pyqtSlot(str)
    def append_color_message(self, text):
        self.append_worker_message(self.color_log, text)

    @QtCore.pyqtSlot(str)
    def append_stabilize_message(self, text):
        self.append_worker_message(self.stabilize_log, text)

    @QtCore.pyqtSlot(str)
    def append_cleanup_message(self, text):
        self.append_worker_message(self.cleanup_log, text)

    @QtCore.pyqtSlot(str)
    def append_codec_message(self, text):
        self.append_worker_message(self.codec_log, text)

    @QtCore.pyqtSlot(str)
    def append_image_message(self, text):
        self.append_worker_message(self.image_log, text)

    @QtCore.pyqtSlot(str)
    def append_music_message(self, text):
        self.append_worker_message(self.music_log, text)

    @QtCore.pyqtSlot(str)
    def append_web_message(self, text):
        self.append_worker_message(self.web_log, text)

    @QtCore.pyqtSlot(str)
    def append_ad_message(self, text):
        self.append_worker_message(self.ad_log, text)

    @QtCore.pyqtSlot(str)
    def append_conversion_message(self, text):
        self.append_worker_message(self.conversion_log, text)

    @QtCore.pyqtSlot(str)
    def append_batch_message(self, text):
        self.append_main_log(text)

    def localize_runtime_text(self, text):
        if self.ui_language != 'en':
            return text
        exact = {
            'Avbrutet.': 'Cancelled.',
            'Bildoptimering avbruten.': 'Image optimization cancelled.',
            'Videokonvertering avbruten.': 'Video conversion cancelled.',
            'Konvertering avbruten.': 'Conversion cancelled.',
            'Inga videofiler hittades.': 'No video files found.',
            'Ljud/videojobb avbrutet.': 'Audio/video job cancelled.',
            'INFO: Inga filer hittades i mappen.': 'INFO: No files found in the folder.',
            'INFO: Flytt till karantän avbröts.': 'INFO: Quarantine move cancelled.',
            'INFO: Färgprofilkonvertering avbruten.': 'INFO: Color profile conversion cancelled.',
            'INFO: Videostabilisering avbruten.': 'INFO: Video stabilization cancelled.',
            'INFO: Ljudbearbetning avbruten.': 'INFO: Audio processing cancelled.',
            'INFO: Codec-rapport avbruten.': 'INFO: Codec report cancelled.',
            'INFO: Inga ljud- eller videofiler hittades.': 'INFO: No audio or video files were found.',
            'INFO: Inga mediafiler hittades i mappen.': 'INFO: No media files found in the folder.',
            'Inga stödda bilder hittades (JPG, PNG, WEBP, TIFF, BMP, HEIC/HEIF, AVIF).': 'No supported images found (JPG, PNG, WEBP, TIFF, BMP, HEIC/HEIF, AVIF).',
            'Konverteringen avslutad.': 'Conversion finished.',
            'Bearbetningen avslutad. Kontrollera eventuella DELVIS/FEL ovan.': 'Processing finished. Check any PARTIAL/ERROR messages above.',
            'Mapp MUSIK_DVD är klar att brännas som data-DVD. För ISO-installera xorriso, genisoimage eller mkisofs.': 'The MUSIK_DVD folder is ready to burn as a data DVD. Install xorriso, genisoimage or mkisofs to create an ISO.',
        }
        if text in exact:
            return exact[text]
        replacements = (
            ('KONVERTERINGSFEL:', 'CONVERSION ERROR:'), ('Bildspel kunde inte skapas:', 'Could not create slideshow:'), ('Bildspel sparat:', 'Slideshow saved:'), ('Välj minst en bild till bildspelet.', 'Choose at least one image for the slideshow.'), ('FFmpeg saknas. Installera FFmpeg, lägg till det i PATH eller välj dess mapp under Verktyg → Externa verktyg…', 'FFmpeg is missing. Install FFmpeg, add it to PATH, or choose its folder under Tools → External tools…'), ('Ljudspår borttaget; video kopierad utan omkodning', 'Audio removed; video copied without re-encoding'), ('Ljudspår extraherat', 'Audio track extracted'), ('Flyttad till karantän:', 'Moved to quarantine:'), ('Kunde inte flytta', 'Could not move'), ('Skanningen klar.', 'Scan complete.'), ('dubblettgrupper hittades.', 'duplicate groups found.'), ('Stabiliserad kopia:', 'Stabilized copy:'), ('Normaliserad:', 'Normalized:'), ('Brusreducerad:', 'Noise reduced:'), ('Färgprofilkonvertering avbruten', 'Color profile conversion cancelled'), ('Videostabilisering avbruten', 'Video stabilization cancelled'), ('Ljudbearbetning avbruten', 'Audio processing cancelled'), ('Codec-rapport klar.', 'Codec report complete.'), ('filer analyserades.', 'files analyzed.'), ('ANNONSFEL', 'AD ERROR'), ('BILDFEL', 'IMAGE ERROR'),
            ('HOPPADES ÖVER:', 'SKIPPED:'), ('KLART:', 'DONE:'), ('KLAR:', 'DONE:'), ('FEL:', 'ERROR:'), ('INFO:', 'INFO:'),
            ('Kopierad:', 'Copied:'), ('Sparad:', 'Saved:'), ('Sparad ', 'Saved '), ('Annons ', 'Ad '),
            (' bilder sparade', ' images saved'), (' hittade ', ' found '), (' unika galleribilder (hämtar samtliga)', ' unique gallery images (downloading all)'),
            (' av ', ' of '), (' byte;', ' bytes;'), (' byte)', ' bytes)'), ('Ingen bildstorlek tillgänglig:', 'No image size available:'),
            ('Inga ljudfiler hittades', 'No audio files found'), ('Inga bilder eller videor hittades.', 'No images or videos found.'),
        )
        for old, new in replacements:
            text = text.replace(old, new)
        return text

    def record(self, text):
        formatted = self.format_worker_message(text)
        if text.startswith(('FEL', 'BILDFEL', 'ANNONSFEL', 'KONVERTERINGSFEL', 'ERROR')) or 'DELVIS' in text or 'PARTIAL' in text:
            LOGGER.error(formatted)
        else:
            LOGGER.info(formatted)

    def show_message(self, kind, title, text, *args):
        dialog_method = getattr(QtWidgets.QMessageBox, kind)
        return dialog_method(self, self.translated(title), self.translated(text), *args)

    def translated(self, text):
        if self.ui_language == 'en':
            return UI_TRANSLATIONS.get(text, text)
        inverse = getattr(self, '_inverse_ui_translations', None)
        if inverse is None:
            inverse = {value: key for key, value in UI_TRANSLATIONS.items()}
            self._inverse_ui_translations = inverse
        return inverse.get(text, text)

    def apply_language(self):
        self.setWindowTitle('MediaForge')
        for widget in self.findChildren(QtWidgets.QWidget):
            if isinstance(widget, (QtWidgets.QLabel, QtWidgets.QPushButton, QtWidgets.QCheckBox, QtWidgets.QRadioButton)):
                try:
                    current = widget.text()
                    changed = self.translated(current)
                    if changed != current:
                        widget.setText(changed)
                except (RuntimeError, TypeError):
                    pass
            if hasattr(widget, 'placeholderText') and hasattr(widget, 'setPlaceholderText'):
                current = widget.placeholderText()
                changed = self.translated(current)
                if changed != current:
                    widget.setPlaceholderText(changed)
            if isinstance(widget, QtWidgets.QGroupBox):
                current = widget.title()
                changed = self.translated(current)
                if changed != current:
                    widget.setTitle(changed)
            if isinstance(widget, QtWidgets.QSpinBox):
                current = widget.suffix()
                changed = self.translated(current)
                if changed != current:
                    widget.setSuffix(changed)
            if hasattr(widget, 'empty_text'):
                widget.empty_text = self.translated(widget.empty_text)
                widget.update()
            if isinstance(widget, QtWidgets.QComboBox):
                for index in range(widget.count()):
                    current = widget.itemText(index)
                    changed = self.translated(current)
                    if changed != current:
                        widget.setItemText(index, changed)
        for index in range(self.tabs.count()):
            current = self.tabs.tabText(index)
            self.tabs.setTabText(index, self.translated(current))
        if hasattr(self, 'duplicate_table'):
            self.duplicate_table.setHorizontalHeaderLabels([self.translated(label) for label in ('Grupp', 'Behåll', 'Fil', 'Matchning')])
            for row in range(self.duplicate_table.rowCount()):
                item = self.duplicate_table.item(row, 3)
                if item is not None:
                    item.setText(self.translated(item.text()))
        if hasattr(self, 'codec_table'):
            headers = ('Fil', 'Container', 'Längd', 'Video-codec', 'Upplösning', 'Bildfrekvens', 'Video-bitrate', 'Ljud-codec', 'Ljudformat', 'Ljud-bitrate', 'Fel')
            self.codec_table.setHorizontalHeaderLabels([self.translated(header) for header in headers])
        if getattr(self, 'tray_icon', None):
            self.tray_open_action.setText(self.translated('Öppna MediaForge'))
            self.tray_update_action.setText(self.translated('Sök efter uppdatering…'))
            self.tray_minimize_action.setText(self.translated('Minimera till systemfältet'))
            self.tray_quit_action.setText(self.translated('Avsluta MediaForge'))
        if hasattr(self, 'output_mode'):
            self.update_processing_output_mode()
        if hasattr(self, 'estimate_button'):
            self.estimate_button.setAccessibleName(self.translated('Beräkna tid och diskutrymme'))
        if hasattr(self, 'batch_estimate_label'):
            self.batch_estimate_label.setAccessibleName(self.translated('Beräkning av tid och diskutrymme'))
            self.batch_estimate_label.setToolTip(self.translated('Utrymmet uppskattas från källfilernas storlek. I överskrivningsläge behövs tillfälligt ungefär storleken på den största filen; bearbetning kan ändra resultatstorleken. Tidsprognosen bygger på uppmätt hastighet under det aktuella jobbet.'))
            self.render_batch_estimate()
        if hasattr(self, 'file_menu'):
            self.retranslate_menu_bar()
        self.apply_accessibility_labels()

    def apply_accessibility_labels(self):
        self.setAccessibleName('MediaForge')
        self.setAccessibleDescription(self.translated('MediaForge för bearbetning av foto och video'))
        self.menuBar().setAccessibleName(self.translated('Huvudmeny'))
        self.tabs.setAccessibleName(self.translated('Arbetsflikar'))
        self.tabs.setAccessibleDescription(self.translated('Använd piltangenterna eller Ctrl+Tab för att växla mellan synliga verktygsflikar.'))
        self.tabs.tabBar().setAccessibleName(self.translated('Flikraden'))
        self.activity_log.setAccessibleName(self.translated('Aktivitetslogg'))
        self.log.setAccessibleName(self.translated('Mappjobb-logg'))
        self.mode_combo.setAccessibleName(self.mode_label.text())
        self.language_combo.setAccessibleName(self.language_label.text())
        self.image_preset_combo.setAccessibleName(self.translated('Förinställning för bildförbättring'))
        image_preset_hint = self.translated('Välj en bildförinställning och justera sedan inställningarna vid behov.')
        self.image_preset_combo.setToolTip(image_preset_hint)
        self.image_preset_combo.setAccessibleDescription(image_preset_hint)
        self.video_preset_combo.setAccessibleName(self.translated('Förinställning för videokonvertering'))
        video_preset_hint = self.translated('Välj en videoförinställning och justera sedan inställningarna vid behov.')
        self.video_preset_combo.setToolTip(video_preset_hint)
        self.video_preset_combo.setAccessibleDescription(video_preset_hint)
        for slider in self.sliders.values():
            if not slider.accessibleDescription() or slider.property('_mediaforgeAutoAccessibleDescription'):
                slider.setAccessibleDescription(self.translated('Använd vänster/höger piltangent för att justera värdet.'))
                slider.setProperty('_mediaforgeAutoAccessibleDescription', True)
        for index in range(self.tabs.count()):
            page = self.tabs.widget(index)
            page.setAccessibleName(self.tabs.tabText(index))
            for editor in page.findChildren(QtWidgets.QPlainTextEdit):
                if not editor.accessibleName() or editor.property('_mediaforgeAutoAccessibleName'):
                    editor.setAccessibleName(self.translated('Logg för {tool}').format(tool=page.accessibleName()))
                    editor.setProperty('_mediaforgeAutoAccessibleName', True)

        def set_automatic_name(widget, name):
            if name and (not widget.accessibleName() or widget.property('_mediaforgeAutoAccessibleName')):
                widget.setAccessibleName(name)
                widget.setProperty('_mediaforgeAutoAccessibleName', True)

        for button in self.findChildren(QtWidgets.QAbstractButton):
            if button.text().strip():
                set_automatic_name(button, button.text().replace('&', ''))
            if button.toolTip() and (not button.accessibleDescription() or button.property('_mediaforgeAutoAccessibleDescription')):
                button.setAccessibleDescription(self.translated(button.toolTip()))
                button.setProperty('_mediaforgeAutoAccessibleDescription', True)
        for widget in self.findChildren(QtWidgets.QWidget):
            if isinstance(widget, QtWidgets.QLineEdit):
                placeholder = widget.placeholderText().strip()
                if placeholder:
                    set_automatic_name(widget, placeholder)
            if widget.toolTip() and (not widget.accessibleDescription() or widget.property('_mediaforgeAutoAccessibleDescription')):
                widget.setAccessibleDescription(self.translated(widget.toolTip()))
                widget.setProperty('_mediaforgeAutoAccessibleDescription', True)

        controls = (QtWidgets.QLineEdit, QtWidgets.QComboBox, QtWidgets.QSpinBox,
                    QtWidgets.QDoubleSpinBox, QtWidgets.QSlider, QtWidgets.QPlainTextEdit,
                    QtWidgets.QListWidget, QtWidgets.QTableWidget, QtWidgets.QProgressBar)

        def assign_buddy(label, field):
            if label is None or field is None or not label.text().strip():
                return
            try:
                label.setBuddy(field)
                set_automatic_name(field, label.text().replace('&', ''))
            except (AttributeError, RuntimeError):
                pass

        def associate_layout(layout):
            if isinstance(layout, QtWidgets.QFormLayout):
                for row in range(layout.rowCount()):
                    label_item = layout.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole)
                    field_item = layout.itemAt(row, QtWidgets.QFormLayout.ItemRole.FieldRole)
                    if label_item and field_item:
                        assign_buddy(label_item.widget(), field_item.widget())
            elif isinstance(layout, QtWidgets.QGridLayout):
                labels = []
                fields = []
                for item_index in range(layout.count()):
                    item = layout.itemAt(item_index)
                    widget = item.widget()
                    row, column, _row_span, _column_span = layout.getItemPosition(item_index)
                    if isinstance(widget, QtWidgets.QLabel):
                        labels.append((row, column, widget))
                    elif isinstance(widget, controls):
                        fields.append((row, column, widget))
                for row, column, field in fields:
                    candidates = [(label_column, label) for label_row, label_column, label in labels
                                  if label_row == row and label_column < column]
                    if candidates:
                        assign_buddy(max(candidates, key=lambda pair: pair[0])[1], field)
            elif isinstance(layout, QtWidgets.QBoxLayout):
                preceding_label = None
                for item_index in range(layout.count()):
                    item = layout.itemAt(item_index)
                    widget = item.widget()
                    nested = item.layout()
                    if isinstance(widget, QtWidgets.QLabel):
                        preceding_label = widget
                    elif isinstance(widget, controls):
                        if preceding_label is not None:
                            assign_buddy(preceding_label, widget)
                        preceding_label = None
                    elif widget is not None:
                        preceding_label = None
                    if nested is not None:
                        preceding_label = None
                        associate_layout(nested)
            else:
                for item_index in range(layout.count()):
                    nested = layout.itemAt(item_index).layout()
                    if nested is not None:
                        associate_layout(nested)

        if self.centralWidget() and self.centralWidget().layout():
            associate_layout(self.centralWidget().layout())
        for parent_widget in self.findChildren(QtWidgets.QWidget):
            child_layout = parent_widget.layout()
            if child_layout is not None:
                associate_layout(child_layout)

    def change_ui_language(self, index):
        language = self.language_combo.itemData(index)
        if language and language != self.ui_language:
            self.ui_language = language
            self.ui_settings.setValue('language', language)
            self.apply_language()
            LOGGER.info('Interface language changed to %s', language)

    def change_media_mode(self, index):
        mode = self.mode_combo.itemData(index)
        if mode:
            self.media_mode = mode
            self.ui_settings.setValue('mediaMode', mode)
            self.apply_media_mode()
            QtCore.QTimer.singleShot(0, self.refresh_tab_visibility_menu)
            LOGGER.info('Visible tab mode changed to %s', mode)

    def apply_media_mode(self):
        for index in range(self.tabs.count()):
            widget = self.tabs.widget(index)
            category = widget.property('mediaMode') or 'both'
            key = str(widget.property('tabVisibilityKey'))
            in_mode = self.media_mode == 'all' or category == 'both' or category == self.media_mode
            simple_visible = not self.simple_mode or key in SIMPLE_TAB_KEYS
            self.tabs.setTabVisible(index, in_mode and key not in self.hidden_tabs and simple_visible)
        visible = [i for i in range(self.tabs.count()) if self.tabs.isTabVisible(i)]
        has_visible_tabs = bool(visible)
        self.tabs.setVisible(has_visible_tabs)
        self.no_tabs_panel.setVisible(not has_visible_tabs)
        self.processing_panel.setVisible(has_visible_tabs)
        if not has_visible_tabs:
            self.progress.hide()
            self.log.hide()
            LOGGER.info('Alla flikar är dolda; välj flikar från menyn Flikar')
        current = self.tabs.currentWidget()
        if current is not None and not self.tabs.isTabVisible(self.tabs.indexOf(current)) and visible:
            preferred = next((i for i in visible if self.tabs.widget(i).property('mediaMode') == self.media_mode), None)
            self.tabs.setCurrentIndex(preferred if preferred is not None else visible[0])

    def open_donation(self):
        qr_pixmap = swish_qr_pixmap()
        if qr_pixmap is None:
            self.show_message('warning', 'Stöd MediaForge', 'Swish-QR-koden kunde inte skapas.')
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Stöd MediaForge'))
        dialog.setWindowIcon(self.brand)
        dialog.setMinimumWidth(420)
        dialog.setStyleSheet('''
            QDialog { background: #f4f7f8; }
            QLabel { color: #233447; }
            QFrame#donationHero { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #26a269, stop:1 #176c52); border-radius: 16px; }
            QFrame#donationCard { background: white; border: 1px solid #dce6e8; border-radius: 12px; }
            QPushButton { background: #16895f; color: white; border: 0; border-radius: 9px; padding: 10px 18px; font-weight: 700; }
            QPushButton:hover { background: #11734f; }
            QPushButton#secondary { background: #e8eef0; color: #233447; }
            QPushButton#secondary:hover { background: #dbe5e8; }
        ''')
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(14)
        hero = QtWidgets.QFrame()
        hero.setObjectName('donationHero')
        hero_layout = QtWidgets.QVBoxLayout(hero)
        hero_layout.setContentsMargins(20, 18, 20, 18)
        heading = QtWidgets.QLabel('💚  ' + self.translated('Stöd MediaForge'))
        heading.setStyleSheet('color:white;font-size:20px;font-weight:800')
        hero_layout.addWidget(heading)
        intro = QtWidgets.QLabel(self.translated('MediaForge är och förblir gratis att använda — för alla. Ingen reklam, inga prenumerationer och inga låsta funktioner. Vill du hjälpa till att hålla utvecklingen igång kan du skicka en frivillig gåva via Swish, Ko-fi eller PayPal med valfritt belopp. Varje bidrag går direkt till fortsatt utveckling av appen. Tack för ditt stöd!'))
        intro.setWordWrap(True)
        intro.setStyleSheet('color:#f0fff7;font-size:13px')
        hero_layout.addWidget(intro)
        layout.addWidget(hero)
        card = QtWidgets.QFrame()
        card.setObjectName('donationCard')
        card_layout = QtWidgets.QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)
        amount_title = QtWidgets.QLabel(self.translated('Välj belopp (valfritt)'))
        amount_title.setStyleSheet('font-weight:700')
        amount_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(amount_title)
        amount_row = QtWidgets.QHBoxLayout()
        amount_row.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        amount_group = QtWidgets.QButtonGroup(card)
        amount_group.setExclusive(True)
        amount_buttons = []
        for preset in (25, 50, 100, 200):
            chip = QtWidgets.QPushButton(f'{preset} kr')
            chip.setCheckable(True)
            chip.setObjectName('secondary')
            chip.setProperty('donationAmount', preset)
            amount_group.addButton(chip)
            amount_row.addWidget(chip)
            amount_buttons.append(chip)
        custom_amount = QtWidgets.QSpinBox()
        custom_amount.setRange(0, 99999)
        custom_amount.setSpecialValueText(self.translated('Eget…'))
        custom_amount.setSuffix(' kr')
        custom_amount.setToolTip(self.translated('Skriv ett eget belopp'))
        amount_row.addWidget(custom_amount)
        card_layout.addLayout(amount_row)
        qr_label = QtWidgets.QLabel()
        qr_label.setPixmap(qr_pixmap)
        qr_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        qr_label.setAccessibleName(self.translated('Swish-QR-kod'))
        card_layout.addWidget(qr_label)
        prompt = QtWidgets.QLabel()
        prompt.setWordWrap(True)
        prompt.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(prompt)
        layout.addWidget(card)
        pay_card = QtWidgets.QFrame()
        pay_card.setObjectName('donationCard')
        pay_layout = QtWidgets.QVBoxLayout(pay_card)
        pay_layout.setContentsMargins(14, 14, 14, 14)
        pay_layout.setSpacing(10)
        swish_button = QtWidgets.QPushButton('💚  ' + self.translated('Öppna Swish'))
        swish_button.clicked.connect(self.open_swish_link)
        pay_layout.addWidget(swish_button)
        kofi_button = QtWidgets.QPushButton('☕  ' + self.translated('Öppna Ko-fi'))
        kofi_button.setObjectName('secondary')
        kofi_button.clicked.connect(lambda: self.open_donation_url(KOFI_URL, {'ko-fi.com', 'www.ko-fi.com'}, 'Ko-fi'))
        pay_layout.addWidget(kofi_button)
        paypal_button = QtWidgets.QPushButton('💙  ' + self.translated('Öppna PayPal'))
        paypal_button.setObjectName('secondary')
        paypal_button.clicked.connect(lambda: self.open_donation_url(
            PAYPAL_URL + (f'/{self._donation_amount}SEK' if getattr(self, '_donation_amount', 0) else ''),
            {'paypal.me'}, 'PayPal'))
        pay_layout.addWidget(paypal_button)
        layout.addWidget(pay_card)
        self._donation_amount = 0

        def refresh_donation():
            amount = int(getattr(self, '_donation_amount', 0))
            pixmap = swish_qr_pixmap(amount)
            if pixmap is not None:
                qr_label.setPixmap(pixmap)
            if amount:
                prompt.setText(self.translated('Skanna QR-koden med Swish-appen. Beloppet {amount} kr är förifyllt men går att ändra.').format(amount=amount))
                paypal_button.setText('💙  ' + self.translated('Öppna PayPal') + f' – {amount} kr')
            else:
                prompt.setText(self.translated('Skanna QR-koden med Swish-appen, välj valfritt belopp och bekräfta.'))
                paypal_button.setText('💙  ' + self.translated('Öppna PayPal'))

        def choose_amount(value):
            self._donation_amount = int(value)
            refresh_donation()

        def chip_toggled(checked, value):
            if not checked:
                return
            custom_amount.blockSignals(True)
            custom_amount.setValue(0)
            custom_amount.blockSignals(False)
            choose_amount(value)

        for chip in amount_buttons:
            chip.toggled.connect(lambda checked, value=chip.property('donationAmount'): chip_toggled(checked, value))

        def custom_amount_changed(value):
            if value:
                for chip in amount_buttons:
                    chip.setChecked(False)
                choose_amount(value)

        custom_amount.valueChanged.connect(custom_amount_changed)
        refresh_donation()
        fixed_note = QtWidgets.QLabel(self.translated('Swish-numret och betalningslänkarna är fast inställda av utvecklaren och kan inte ändras i appen. Swish-numret visas inte i klartext.'))
        fixed_note.setWordWrap(True)
        fixed_note.setStyleSheet('color:#627487;font-size:11px')
        layout.addWidget(fixed_note)
        close_button = QtWidgets.QPushButton(self.translated('Stäng'))
        close_button.setObjectName('secondary')
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button, alignment=QtCore.Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        LOGGER.info('Donation dialog opened (Swish, Ko-fi, PayPal)')

    def open_swish_link(self):
        data = json.dumps({
            'version': 1,
            'payee': {'value': SWISH_NUMBER, 'editable': False},
            'amount': {'value': int(getattr(self, '_donation_amount', 0)), 'editable': True},
            'message': {'value': 'MediaForge', 'editable': True},
        }, separators=(',', ':'))
        url = 'swish://payment?data=' + quote(data, safe='')
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(url)):
            self.show_message('warning', 'Stöd MediaForge', 'Swish-länken kunde inte öppnas.')
            return
        LOGGER.info('Swish payment link opened')

    def open_donation_url(self, value, allowed_hosts, provider):
        from urllib.parse import urlparse
        parsed = urlparse(value)
        if parsed.scheme != 'https' or parsed.hostname not in allowed_hosts or not parsed.path.strip('/'):
            LOGGER.error('Invalid maintainer-configured %s destination; it is not editable in the app', provider)
            self.show_message('warning', 'Stöd MediaForge', 'Betalsidan kunde inte öppnas.')
            return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(value)):
            self.show_message('warning', 'Stöd MediaForge', 'Betalsidan kunde inte öppnas.')
            return
        LOGGER.info('Fixed %s donation destination opened', provider)

    def show_tools_dialog(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Externa verktyg'))
        dialog.setWindowIcon(self.brand)
        dialog.resize(760, 320)
        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(self.translated('Välj mapp för varje verktyg, eller lämna fältet tomt för att använda PATH. Inställningarna sparas automatiskt.'))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        table = QtWidgets.QTableWidget(3, 4, dialog)
        table.setHorizontalHeaderLabels([self.translated('Verktyg'), self.translated('Mapp'), self.translated('Status'), ''])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        tools = (
            ('FFmpeg (ffmpeg + ffprobe)', 'ffmpegFolder', ('ffmpeg', 'ffprobe')),
            ('ExifTool', 'exiftoolFolder', ('exiftool',)),
            (self.translated('ISO-verktyg (xorriso/genisoimage/mkisofs)'), 'isoToolFolder', ('xorriso', 'genisoimage', 'mkisofs')),
        )
        folder_edits = []
        status_labels = []

        def refresh_status(row):
            _name, _key, expected = tools[row]
            resolved = _tool_in_folder(folder_edits[row].text().strip(), expected)
            if resolved:
                status_labels[row].setText(self.translated('Hittad: {path}').format(path=resolved))
                return
            path_found = next((shutil.which(n) for n in expected if shutil.which(n)), None)
            status_labels[row].setText(self.translated('Via PATH: {path}').format(path=path_found) if path_found else self.translated('Saknas'))

        def save_folder(row):
            _name, key, _expected = tools[row]
            folder = folder_edits[row].text().strip()
            self.ui_settings.setValue(key, folder)
            self.ui_settings.sync()
            refresh_status(row)
            LOGGER.info('External tool folder saved: %s = %s', key, folder or '(PATH)')

        for row, (name, key, expected) in enumerate(tools):
            table.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
            edit = QtWidgets.QLineEdit(self.ui_settings.value(key, ''))
            edit.setPlaceholderText(self.translated('Via PATH'))
            edit.editingFinished.connect(lambda row=row: save_folder(row))
            table.setCellWidget(row, 1, edit)
            folder_edits.append(edit)
            status = QtWidgets.QLabel()
            status.setWordWrap(True)
            table.setCellWidget(row, 2, status)
            status_labels.append(status)
            browse = QtWidgets.QPushButton(self.translated('Välj mapp…'))

            def choose_folder(row=row, expected=expected):
                chosen = QtWidgets.QFileDialog.getExistingDirectory(dialog, self.translated('Välj mapp…'), folder_edits[row].text().strip())
                if not chosen:
                    return
                if not _tool_in_folder(chosen, expected):
                    self.show_message('warning', self.translated('Externa verktyg'), self.translated('Hittade inte {exe} i den valda mappen.').format(exe=expected[0]))
                    return
                folder_edits[row].setText(chosen)
                save_folder(row)

            browse.clicked.connect(choose_folder)
            table.setCellWidget(row, 3, browse)
            refresh_status(row)
        layout.addWidget(table)
        close_button = QtWidgets.QPushButton(self.translated('Stäng'))
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button, alignment=QtCore.Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def show_license_dialog(self):
        try:
            license_text = LICENSE_FILE.read_text(encoding='utf-8')
        except OSError:
            LOGGER.exception('Could not read the MediaForge license file')
            self.show_message('warning', 'Licens och användningsrättigheter', 'Licensfilen LICENSE kunde inte läsas.')
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Licens och användningsrättigheter'))
        dialog.setWindowIcon(self.brand)
        dialog.resize(620, 520)
        layout = QtWidgets.QVBoxLayout(dialog)
        summary = QtWidgets.QLabel(self.translated('MediaForge använder MIT-licensen. Du får använda, kopiera, ändra och distribuera appen, även privat och kommersiellt, om upphovsrätts- och licenstexten följer med. Programvaran tillhandahålls utan garanti.'))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        full_text_label = QtWidgets.QLabel(self.translated('Fullständig MIT-licenstext'))
        full_text_label.setStyleSheet('font-weight:700')
        layout.addWidget(full_text_label)
        license_view = QtWidgets.QPlainTextEdit()
        license_view.setReadOnly(True)
        license_view.setPlainText(license_text)
        layout.addWidget(license_view, 1)
        close_button = QtWidgets.QPushButton(self.translated('Stäng'))
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button, alignment=QtCore.Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def change_autostart(self, enabled):
        try:
            set_autostart(enabled)
            LOGGER.info('Autostart: %s', 'på' if enabled else 'av')
        except Exception as exc:
            LOGGER.exception('Autostart kunde inte ändras')
            self.autostart_action.blockSignals(True)
            self.autostart_action.setChecked(not enabled)
            self.autostart_action.blockSignals(False)
            self.show_message('warning', 'Autostart kunde inte ändras', str(exc))

    def change_windows_context_menu(self, enabled):
        if sys.platform != 'win32':
            return
        try:
            set_windows_context_menu(enabled)
        except Exception as exc:
            LOGGER.exception('Windows Explorer context-menu integration could not be changed')
            self.windows_context_action.blockSignals(True)
            self.windows_context_action.setChecked(not enabled)
            self.windows_context_action.blockSignals(False)
            self.show_message('warning', 'Windows Explorer', str(exc))

    def change_image_viewer_integration(self, enabled):
        try:
            set_image_viewer_integration(enabled)
            if enabled:
                self.show_message('information', 'MediaForge', self.translated('Standardprogram ändras inte. Välj MediaForge manuellt i operativsystemets inställningar.'))
        except Exception as exc:
            LOGGER.exception('Image viewer integration could not be changed')
            self.viewer_integration_action.blockSignals(True)
            self.viewer_integration_action.setChecked(not enabled)
            self.viewer_integration_action.blockSignals(False)
            self.show_message('warning', 'MediaForge', str(exc))

    def change_keep_awake(self, enabled):
        self.ui_settings.setValue('keepAwakeDuringJobs', bool(enabled))
        self.ui_settings.sync()
        if enabled:
            self.keep_awake_timer.start()
            self.update_keep_awake_state()
        else:
            self.keep_awake_timer.stop()
            self.set_system_awake(False)

    def _has_active_job_worker(self):
        for name, worker in vars(self).items():
            if name == 'git_update_worker' or not isinstance(worker, QtCore.QThread):
                continue
            try:
                if worker.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def update_keep_awake_state(self):
        enabled = bool(getattr(self, 'keep_awake_action', None) and self.keep_awake_action.isChecked())
        self.set_system_awake(enabled and self._has_active_job_worker())

    def _stop_keep_awake_process(self):
        process = self.keep_awake_process
        self.keep_awake_process = None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
        except OSError:
            LOGGER.warning('Could not stop the keep-awake helper process', exc_info=True)

    def set_system_awake(self, active):
        active = bool(active)
        if active == self.keep_awake_active:
            return
        if sys.platform == 'win32':
            try:
                import ctypes
                continuous = 0x80000000
                system_required = 0x00000001
                state = continuous | system_required if active else continuous
                if not ctypes.windll.kernel32.SetThreadExecutionState(state):
                    raise ctypes.WinError()
            except Exception:
                LOGGER.exception('Could not update Windows sleep-inhibition state')
                return
        elif sys.platform == 'darwin':
            if active:
                executable = shutil.which('caffeinate')
                if not executable:
                    LOGGER.warning('caffeinate is unavailable; cannot keep macOS awake')
                    return
                self.keep_awake_process = subprocess.Popen([executable, '-is'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif self.keep_awake_process is not None:
                self._stop_keep_awake_process()
        elif sys.platform.startswith('linux'):
            if active:
                executable = shutil.which('systemd-inhibit')
                sleep = shutil.which('sleep')
                if not executable or not sleep:
                    LOGGER.warning('systemd-inhibit is unavailable; cannot keep Linux awake')
                    return
                self.keep_awake_process = subprocess.Popen(
                    [executable, '--what=sleep', '--who=MediaForge', '--why=Media processing is active', '--mode=block', sleep, 'infinity'],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            elif self.keep_awake_process is not None:
                self._stop_keep_awake_process()
        else:
            LOGGER.warning('Keep-awake protection is unsupported on %s', sys.platform)
            return
        self.keep_awake_active = active
        LOGGER.info('Keep-awake protection %s', 'active' if active else 'released')

    def launch_maintenance_launcher(self, windows_flags, unix_flags):
        if sys.platform == 'win32':
            launcher = APP_DIR / 'Starta_Fotoverktyg.ps1'
            if not launcher.is_file():
                raise FileNotFoundError(launcher)
            command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), *windows_flags, '-WaitForPid', str(os.getpid())]
            subprocess.Popen(command, cwd=APP_DIR, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        else:
            launcher = APP_DIR / 'start_mediaforge.sh'
            if not launcher.is_file():
                raise FileNotFoundError(launcher)
            command = ['/bin/bash', str(launcher), *unix_flags, '--wait-for-pid', str(os.getpid())]
            if sys.platform == 'darwin':
                import shlex
                SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
                helper = SETTINGS_DIR / 'python_maintenance.command'
                command_line = ' '.join(shlex.quote(part) for part in command)
                helper.write_text(
                    '#!/bin/bash\ncd -- ' + shlex.quote(str(APP_DIR)) + '\n' + command_line + '\n'
                    'status=$?\necho\nprintf "MediaForge updater finished (exit %s). Press Return to close this window." "$status"\n'
                    'read -r _\nexit "$status"\n',
                    encoding='utf-8',
                )
                helper.chmod(0o700)
                subprocess.Popen(['open', '-a', 'Terminal', str(helper)], cwd=APP_DIR)
            else:
                terminal_args = None
                for terminal, prefix in (
                    ('x-terminal-emulator', ['-e']),
                    ('gnome-terminal', ['--']),
                    ('konsole', ['-e']),
                    ('xterm', ['-e']),
                ):
                    executable = shutil.which(terminal)
                    if executable:
                        terminal_args = [executable, *prefix, *command]
                        break
                if terminal_args is None:
                    raise RuntimeError(self.translated('A terminal emulator is required to update Python on this Linux system. Run start_mediaforge.sh from a terminal.'))
                subprocess.Popen(terminal_args, cwd=APP_DIR)
        LOGGER.info('Maintenance task delegated to app-local launcher')
        self.close()

    def update_all_python_packages(self):
        prompt = self.translated('Detta stänger MediaForge och uppdaterar paketen i den gemensamma Python-installationen för ditt användarkonto. Andra program som använder samma Python kan också påverkas. Fortsätta?')
        if QtWidgets.QMessageBox.question(
            self, self.translated('Python-uppdatering'), prompt,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        ) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            self.launch_maintenance_launcher(['-UpdatePackages'], ['--update-packages'])
        except Exception as exc:
            LOGGER.exception('Could not start Python package update')
            self.show_message('critical', 'Python-uppdatering', str(exc))

    def change_auto_update_check(self, enabled):
        self.ui_settings.setValue('autoUpdateCheck', bool(enabled))
        self.ui_settings.sync()
        if enabled:
            self.schedule_auto_update_check(initial=True)
            LOGGER.info('Automatisk uppdatering kl. 00:00 aktiverad')
        else:
            if hasattr(self, 'auto_update_timer'):
                self.auto_update_timer.stop()
            LOGGER.info('Tyst versionssökning avstängd')

    def schedule_auto_update_check(self, initial=False):
        if not hasattr(self, 'auto_update_timer') or not self.auto_update_action.isChecked():
            if hasattr(self, 'auto_update_timer'):
                self.auto_update_timer.stop()
            return
        try:
            last_check = float(self.ui_settings.value('lastAutoUpdateCheck', 0))
        except (TypeError, ValueError):
            last_check = 0
        now = datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        due = initial and last_check < midnight.timestamp()
        next_midnight = midnight + timedelta(days=1)
        delay_ms = 30_000 if due else int((next_midnight.timestamp() - time.time()) * 1000)
        self.auto_update_timer.start(max(1000, delay_ms))

    def run_scheduled_update_check(self):
        if not self.auto_update_action.isChecked():
            return
        if self._git_update_worker_active or self._has_active_job_worker():
            LOGGER.info('Automatisk uppdatering skjuts upp: ett jobb pågår')
            self.auto_update_timer.start(5 * 60 * 1000)
            return
        self.ui_settings.setValue('lastAutoUpdateCheck', time.time())
        self.ui_settings.sync()
        self.schedule_auto_update_check()
        self.start_release_update_check(silent=True)

    def start_release_update_check(self, silent):
        if self._git_update_worker_active:
            return
        self._git_update_worker_active = True
        if not silent:
            self.release_update_action.setEnabled(False)
            self.release_update_action.setText(self.translated('Söker efter senaste release…'))
        self.git_update_worker = ReleaseUpdateWorker(apply_update=False)
        self._git_update_worker_mode = ('check', silent)
        self._git_update_worker_result = None
        self.git_update_worker.result_ready.connect(self.store_git_update_worker_result)
        self.git_update_worker.finished.connect(self.git_update_worker_finished)
        self.git_update_worker.start()

    def check_release_update(self):
        self.start_release_update_check(silent=False)

    @QtCore.pyqtSlot(object)
    def store_git_update_worker_result(self, result):
        self._git_update_worker_result = result

    @QtCore.pyqtSlot()
    def git_update_worker_finished(self):
        mode = getattr(self, '_git_update_worker_mode', ('check', False))
        result = self._git_update_worker_result or {'status': 'error', 'message': self.translated('Uppdateringskontrollen kunde inte genomföras.')}
        self.git_update_worker = None
        self._git_update_worker_result = None
        self._git_update_worker_active = False
        if mode[0] == 'check':
            self.finish_release_update_check(result, mode[1])
        else:
            self.finish_release_update(result)

    def finish_release_update_check(self, result, silent):
        self.release_update_action.setEnabled(True)
        self.release_update_action.setText(self.translated('Sök efter uppdatering…'))
        status = result.get('status')
        tag = result.get('tag', '')
        if status == 'current':
            if result.get('local_ahead'):
                LOGGER.info('Den lokala kopian är nyare än senaste GitHub-releasen %s', tag)
                message = self.translated('Den här kopian är redan nyare än senaste releasen ({tag}).').format(tag=tag)
            else:
                LOGGER.info('Senaste GitHub-releasen %s finns redan lokalt', tag)
                message = self.translated('MediaForge har redan senaste releasen ({tag}).').format(tag=tag)
            if not silent:
                self.show_message('information', 'GitHub-uppdatering', message)
            return
        if status == 'available':
            if silent:
                if self._has_active_job_worker():
                    LOGGER.info('Automatisk uppdatering skjuts upp: ett jobb pågår')
                    self.auto_update_timer.start(5 * 60 * 1000)
                else:
                    self.apply_release_update()
                return
            local, remote = result['local'], result['remote']
            changed_files = result.get('changed_files', [])
            LOGGER.info('Ny GitHub-release %s upptäckt: %s -> %s (%d ändrade filer)', tag, local, remote, len(changed_files))
            prompt = self.translated('Ny GitHub-release {tag} finns tillgänglig ({local} → {remote}). Uppdatera nu? Appen startas om automatiskt efteråt.').format(tag=tag, local=local[:10], remote=remote[:10])
            if result.get('method') == 'archive':
                prompt += '\n\n' + self.translated('Git saknas i den här installationen. Endast appfiler ersätts; inställningar och användardata lämnas kvar. En tillfällig säkerhetskopia tas bort efter verifierad uppdatering.')
            if changed_files:
                shown_files = changed_files[:8]
                file_list = '\n'.join('• ' + path for path in shown_files)
                if len(changed_files) > len(shown_files):
                    file_list += '\n' + self.translated('… och {count} till').format(count=len(changed_files) - len(shown_files))
                prompt += '\n\n' + self.translated('Filer som ändrats:') + '\n' + file_list
            else:
                prompt += '\n\n' + self.translated('Commit-ID:t skiljer sig, men inga filer innehåller ändringar.')
            reply = QtWidgets.QMessageBox.question(
                self, self.translated('GitHub-uppdatering'), prompt,
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if reply == QtWidgets.QMessageBox.StandardButton.Yes:
                self.apply_release_update()
            else:
                LOGGER.info('Användaren avböjde GitHub-releaseuppdateringen')
            return
        if status == 'skipped':
            reason = result.get('reason', '')
            if reason == 'wrong_repository':
                message = self.translated('Uppdatering kräver en ren Git-kopia av MediaForge.')
            elif reason == 'dirty_worktree':
                message = self.translated('Git-arbetskopian innehåller ändringar. Spara, stash:a eller återställ dem innan uppdatering.')
            elif reason == 'protected_branch':
                message = self.translated('Uppdatering är spärrad på main, master och frikopplade arbetskopior.')
            elif reason == 'not_fast_forward':
                message = self.translated('Kan inte uppdatera säkert eftersom den lokala grenen inte kan snabbspolas till releasen.')
            elif reason == 'git_unavailable':
                message = self.translated('Git saknas i PATH och uppdateraren kan därför inte verifiera arbetskopian. Installera Git eller använd en källkodsinstallation utan .git-mapp.')
            else:
                message = self.translated('Uppdateringskontrollen kunde inte genomföras.')
            LOGGER.info('GitHub-releaseuppdatering hoppas över: %s', reason)
            if not silent:
                self.show_message('information', 'GitHub-uppdatering', message)
            return
        if status == 'cancelled':
            LOGGER.info('GitHub-releasekontroll avbröts')
            return
        message = result.get('message', self.translated('Uppdateringskontrollen kunde inte genomföras.'))
        LOGGER.warning('GitHub-releasekontroll misslyckades: %s', message)
        if not silent:
            self.show_message('warning', 'GitHub-uppdatering', self.translated('GitHub-uppdateringen misslyckades:') + '\n' + message)

    def apply_release_update(self):
        if self._git_update_worker_active:
            return
        self._git_update_worker_active = True
        self.release_update_action.setEnabled(False)
        self.tabs.setEnabled(False)
        self.release_update_action.setText(self.translated('Installerar release…'))
        self.git_update_worker = ReleaseUpdateWorker(apply_update=True)
        self._git_update_worker_mode = ('apply', False)
        self._git_update_worker_result = None
        self.git_update_worker.result_ready.connect(self.store_git_update_worker_result)
        self.git_update_worker.finished.connect(self.git_update_worker_finished)
        self.git_update_worker.start()

    def finish_release_update(self, result):
        self.tabs.setEnabled(True)
        self.release_update_action.setEnabled(True)
        self.release_update_action.setText(self.translated('Sök efter uppdatering…'))
        if result.get('status') == 'updated':
            LOGGER.info('GitHub-release %s installerad: %s -> %s', result.get('tag'), result.get('local'), result.get('remote'))
            self.restart_after_release_update()
            return
        if result.get('status') == 'current':
            tag = result.get('tag', '')
            message = self.translated('Den här kopian är redan nyare än senaste releasen ({tag}).').format(tag=tag) if result.get('local_ahead') else self.translated('MediaForge har redan senaste releasen ({tag}).').format(tag=tag)
            self.show_message('information', 'GitHub-uppdatering', message)
            return
        message = result.get('message') or result.get('reason') or self.translated('Uppdateringen misslyckades. MediaForge startas inte om.')
        LOGGER.error('GitHub-releaseuppdateringen slutfördes inte: %s', message)
        self.show_message('warning', 'GitHub-uppdatering', self.translated('Uppdateringen misslyckades. MediaForge startas inte om.') + '\n' + message)

    def restart_after_release_update(self):
        try:
            command = [sys.executable, str(APP_DIR / 'fotoverktyg.pyw'), *sys.argv[1:]]
            helper = """import os, sys, time, subprocess
pid = int(sys.argv[1])
if os.name == 'nt':
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if handle:
        kernel.WaitForSingleObject(handle, 0xffffffff)
        kernel.CloseHandle(handle)
else:
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.2)
subprocess.Popen(sys.argv[2:], cwd=os.path.dirname(sys.argv[3]),
                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
"""
            subprocess.Popen([sys.executable, '-c', helper, str(os.getpid()), *command],
                             cwd=APP_DIR, env=os.environ.copy(), close_fds=True,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self._git_update_restart_pending = True
            self._force_close = True
            LOGGER.info('MediaForge startas om tyst efter GitHub-uppdatering')
            if self.close():
                QtWidgets.QApplication.quit()
        except Exception as exc:
            LOGGER.exception('Kunde inte starta om MediaForge efter uppdatering')
            self.show_message('warning', 'GitHub-uppdatering', self.translated('Uppdateringen misslyckades. MediaForge startas inte om.') + '\n' + str(exc))

    def offer_missing_dependencies(self):
        import importlib.util
        missing = [name for module, name in [('pillow_heif', 'pillow-heif'), ('piexif', 'piexif')] if importlib.util.find_spec(module) is None]
        if missing:
            reply = self.show_message('question', 'Saknade tillägg', self.translated('Installera saknade frivilliga Python-tillägg?') + '\n' + ', '.join(missing) + '\n' + self.translated('Ingenting installeras utan ditt godkännande.'))
            if reply == QtWidgets.QMessageBox.StandardButton.Yes:
                self.install_packages(missing)

    def manage_dependencies(self):
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle(self.translated('Python-tillägg'))
        dialog.setText(self.translated('Installera/uppdatera Pillow, pillow-heif och piexif?\nDetta använder samma Python-miljö som appen.\nPyQt6 uppdateras inte medan appen körs; uppdatera det efter att appen stängts.'))
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No)
        if dialog.exec() == QtWidgets.QMessageBox.StandardButton.Yes:
            self.install_packages(['Pillow', 'pillow-heif', 'piexif'])

    def install_packages(self, packages):
        if getattr(self, 'pip_worker', None) and self.pip_worker.isRunning():
            return
        self.deps_action.setEnabled(False)
        LOGGER.info('Installation/uppdatering startad: %s', ', '.join(packages))
        self.pip_worker = PipWorker(packages)
        self.pip_worker.finished_install.connect(self.install_finished)
        self.pip_worker.start()

    def install_finished(self, ok, output):
        self.deps_action.setEnabled(True)
        LOGGER.info('Pip-resultat: %s; %s', 'lyckades' if ok else 'misslyckades', output[-1000:])
        self.show_message('information', 'Installation' if ok else 'Installationsfel', ('Klart. Starta om appen för att aktivera tilläggen.\n\n' if ok else 'Installationen misslyckades.\n\n') + output)

    def build_web_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'Webbbilder → JPEG')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Direkta HTTPS-länkar till bildfiler. En länk per rad; stöder JPG, PNG, WEBP, AVIF och HEIC.'))
        self.web_urls = QtWidgets.QPlainTextEdit()
        self.web_urls.setPlaceholderText('https://www.wermlandopera.com/wp-content/smush-webp/2026/05/wo_doing_toppbild_2000x670.jpg.webp')
        layout.addWidget(self.web_urls)
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(QtWidgets.QLabel('Basmapp:'))
        self.web_destination = QtWidgets.QLineEdit(self.load_output_setting('webOutputFolder', OUTPUT_DIR / 'Downloads' / 'WebImages'))
        row.addWidget(self.web_destination)
        browse = QtWidgets.QPushButton('📁 Välj mapp…')
        browse.clicked.connect(self.browse_web_destination)
        row.addWidget(browse)
        layout.addWidget(QtWidgets.QLabel('Bilderna sparas som JPEG i undermappen “Direkta bilder” i vald basmapp.'))
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(QtWidgets.QLabel('JPEG-kvalitet'))
        self.web_quality = QtWidgets.QSpinBox()
        self.web_quality.setRange(50, 100)
        self.web_quality.setValue(95)
        row.addWidget(self.web_quality)
        row.addStretch()
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        self.web_go = QtWidgets.QPushButton('Hämta webbbilder som JPEG')
        self.web_go.clicked.connect(self.start_web_download)
        row.addWidget(self.web_go)
        self.web_stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.web_stop.setEnabled(False)
        self.web_stop.clicked.connect(self.cancel_web_download)
        row.addWidget(self.web_stop)
        self.web_progress = ProgressBar()
        layout.addWidget(self.web_progress)
        self.web_log = QtWidgets.QPlainTextEdit()
        self.web_log.setReadOnly(True)
        layout.addWidget(self.web_log)
        self.web_worker = None

    def browse_web_destination(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Välj basmapp för webbbilder'))
        if path:
            self.web_destination.setText(path)

    def start_web_download(self):
        import re
        from urllib.parse import urlparse
        if self.web_worker and self.web_worker.isRunning():
            return
        urls = list(dict.fromkeys(x.strip() for x in self.web_urls.toPlainText().splitlines() if x.strip()))
        if not urls or not self.web_destination.text().strip():
            self.show_message('information', 'Välj länkar', 'Ange bildlänkar och en basmapp.')
            return
        if any(urlparse(u).scheme != 'https' or not urlparse(u).path.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.avif', '.heic')) or re.search(r'blocket\.se/(?:mobility|recommerce)/item/', u) for u in urls):
            self.show_message('warning', 'Fel länkar', 'Använd direkta HTTPS-bildlänkar här. Blocket-annonser hör hemma i Blocket-fliken.')
            return
        destination = self.require_app_output(self.web_destination.text())
        if destination is None:
            return
        self.web_worker = BlocketWorker(urls, destination, self.web_quality.value())
        self.web_worker.message.connect(self.append_web_message)
        self.web_worker.message.connect(self.record)
        self.web_worker.progress.connect(lambda done, total: (self.web_progress.setMaximum(total), self.web_progress.setValue(done)))
        self.web_worker.finished.connect(self.web_finished)
        self.web_progress.setValue(0)
        self.web_go.setEnabled(False)
        self.web_stop.setEnabled(True)
        LOGGER.info('Webbbilder startade: %d länkar till %s', len(urls), self.web_destination.text())
        self.web_worker.start()

    def cancel_web_download(self):
        if self.web_worker:
            self.web_worker.cancelled = True
            self.web_stop.setEnabled(False)
            LOGGER.info('Webbbilder: avbrott begärt')

    def web_finished(self):
        self.web_go.setEnabled(True)
        self.web_stop.setEnabled(False)
        count = self.web_worker.saved_count
        if count:
            if not self.web_worker.cancelled and not self.web_worker.error_count:
                self.web_urls.clear()
            self.open_output_folder(self.web_worker.destination / 'Direkta bilder')
        self.web_log.appendPlainText(f'Hämtning avslutad: {count} bilder sparade.')
        LOGGER.info('Webbbilder: %d bilder sparade, %d fel', count, self.web_worker.error_count)

    def build_blocket_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'Blocket → JPEG')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Klistra in Blocket-annonser från /mobility/item/ eller /recommerce/forsale/item/, en per rad. Varje annons får en mapp med sin titel.'))
        self.ad_urls = QtWidgets.QPlainTextEdit()
        self.ad_urls.setPlaceholderText('https://www.blocket.se/mobility/item/24141675\nhttps://www.blocket.se/recommerce/forsale/item/27022380')
        layout.addWidget(self.ad_urls)
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(QtWidgets.QLabel('Spara i:'))
        self.ad_destination = QtWidgets.QLineEdit(self.load_output_setting('adOutputFolder', OUTPUT_DIR / 'Downloads' / 'Blocket'))
        self.ad_destination.setPlaceholderText('Välj en basmapp; varje annons får en undermapp med sin titel')
        row.addWidget(self.ad_destination)
        browse = QtWidgets.QPushButton('📁 Välj mapp…')
        browse.clicked.connect(self.browse_ad_destination)
        row.addWidget(browse)
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(QtWidgets.QLabel('JPEG-kvalitet'))
        self.ad_quality = QtWidgets.QSpinBox()
        self.ad_quality.setRange(50, 100)
        self.ad_quality.setValue(95)
        row.addWidget(self.ad_quality)
        row.addStretch()
        layout.addWidget(QtWidgets.QLabel('Använd bara bilder du har rätt att spara/använda. Ingen inloggning eller åtkomstspärr kringgås.'))
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        self.ad_go = QtWidgets.QPushButton('Hämta alla galleribilder som JPEG')
        self.ad_go.clicked.connect(self.start_ad_download)
        row.addWidget(self.ad_go)
        self.ad_stop = QtWidgets.QPushButton('⏹ Avbryt')
        self.ad_stop.setEnabled(False)
        self.ad_stop.clicked.connect(self.cancel_ad_download)
        row.addWidget(self.ad_stop)
        self.ad_progress = ProgressBar()
        layout.addWidget(self.ad_progress)
        self.ad_log = QtWidgets.QPlainTextEdit()
        self.ad_log.setReadOnly(True)
        layout.addWidget(self.ad_log)
        self.ad_worker = None

    def browse_ad_destination(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Välj bildmapp'))
        if path:
            self.ad_destination.setText(path)

    def start_ad_download(self):
        if self.ad_worker and self.ad_worker.isRunning():
            return
        urls = list(dict.fromkeys(x.strip() for x in self.ad_urls.toPlainText().splitlines() if x.strip()))
        if not urls:
            self.show_message('information', 'Ange länkar', 'Ange minst en annonslänk.')
            return
        import re
        if any(not re.fullmatch(r'https://(?:www\.)?blocket\.se/(?:mobility|recommerce/forsale)/item/\d+(?:[/?#].*)?', u) for u in urls):
            self.show_message('warning', 'Fel länkar', 'Använd Blocket-annonslänkar här. Direkta bilder hör hemma i Webbbilder-fliken.')
            return
        if not self.ad_destination.text().strip():
            self.browse_ad_destination()
            if not self.ad_destination.text().strip():
                return
        destination = self.require_app_output(self.ad_destination.text())
        if destination is None:
            return
        self.ad_worker = BlocketWorker(urls, destination, self.ad_quality.value())
        self.ad_worker.message.connect(self.append_ad_message)
        self.ad_worker.message.connect(self.record)
        self.ad_worker.progress.connect(lambda done, total: (self.ad_progress.setMaximum(total), self.ad_progress.setValue(done)))
        self.ad_worker.finished.connect(self.ad_finished)
        self.ad_progress.setValue(0)
        self.ad_go.setEnabled(False)
        self.ad_stop.setEnabled(True)
        LOGGER.info('Annonsnedladdning startad: %d länkar till %s', len(urls), self.ad_destination.text())
        self.ad_worker.start()

    def cancel_ad_download(self):
        if self.ad_worker:
            self.ad_worker.cancelled = True
            LOGGER.info('Annonsnedladdning: avbrott begärt')
            self.ad_stop.setEnabled(False)

    def ad_finished(self):
        self.ad_go.setEnabled(True)
        self.ad_stop.setEnabled(False)
        count = self.ad_worker.saved_count
        if count:
            if not self.ad_worker.cancelled and not self.ad_worker.error_count:
                self.ad_urls.clear()
            folders = self.ad_worker.saved_folders
            self.open_output_folder(next(iter(folders)) if len(folders) == 1 else self.ad_worker.destination)
        self.ad_log.appendPlainText(f'Nedladdning avslutad: {count} bilder sparade.')
        LOGGER.info('Annonsnedladdning: %d bilder sparade, %d fel', count, self.ad_worker.error_count)

    def open_output_folder(self, folder):
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder.resolve()))):
            LOGGER.warning('Kunde inte öppna output-mapp: %s', folder)
            self.show_message('warning', 'Kunde inte öppna mappen', f'Bilderna sparades i: {folder}')
        else:
            LOGGER.info('Output-mapp öppnad: %s', folder)

    def build_conversion_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        self.tabs.addTab(tab, 'AVIF/HEIC → JPEG')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Konvertera AVIF, HEIC och HEIF till JPEG. Originalfilerna sparas oförändrade.'))
        self.conversion_list = QtWidgets.QListWidget()
        layout.addWidget(self.conversion_list, 1)
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        add = QtWidgets.QPushButton('Lägg till bilder…')
        add.clicked.connect(self.add_conversion_files)
        row.addWidget(add)
        clear = QtWidgets.QPushButton('Rensa listan')
        clear.clicked.connect(self.conversion_list.clear)
        row.addWidget(clear)
        layout.addWidget(QtWidgets.QLabel('Spara JPEG-kopior i:'))
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        self.conversion_destination = QtWidgets.QLineEdit(self.load_output_setting('conversionOutputFolder', OUTPUT_DIR / 'Images' / 'JPEG'))
        row.addWidget(self.conversion_destination)
        browse = QtWidgets.QPushButton('📁 Välj mapp…')
        browse.clicked.connect(self.browse_conversion_destination)
        row.addWidget(browse)
        quality_row = QtWidgets.QHBoxLayout()
        layout.addLayout(quality_row)
        quality_row.addWidget(QtWidgets.QLabel('JPEG-kvalitet'))
        self.jpeg_quality = QtWidgets.QSpinBox()
        self.jpeg_quality.setRange(50, 100)
        self.jpeg_quality.setValue(95)
        quality_row.addWidget(self.jpeg_quality)
        quality_row.addStretch()
        self.conversion_metadata = QtWidgets.QCheckBox('Bevara EXIF och färgprofil (kan innehålla GPS)')
        layout.addWidget(self.conversion_metadata)
        layout.addWidget(QtWidgets.QLabel('Genomskinliga områden får vit bakgrund. Samma filnamn får automatiskt nytt löpnummer.'))
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        self.convert_button = QtWidgets.QPushButton('🖼️ Konvertera till JPEG')
        self.convert_button.clicked.connect(self.start_conversion)
        row.addWidget(self.convert_button)
        self.cancel_conversion_button = QtWidgets.QPushButton('Avbryt konvertering')
        self.cancel_conversion_button.setEnabled(False)
        self.cancel_conversion_button.clicked.connect(self.cancel_conversion)
        row.addWidget(self.cancel_conversion_button)
        self.conversion_progress = ProgressBar()
        layout.addWidget(self.conversion_progress)
        self.conversion_log = QtWidgets.QPlainTextEdit()
        self.conversion_log.setReadOnly(True)
        layout.addWidget(self.conversion_log)
        self.conversion_worker = None

    def add_conversion_files(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, self.translated('Välj AVIF/HEIC-bilder'), '', 'AVIF/HEIC (*.avif *.heic *.heif)')
        existing = {self.conversion_list.item(i).text() for i in range(self.conversion_list.count())}
        for path in paths:
            if path not in existing:
                self.conversion_list.addItem(path)

    def browse_conversion_destination(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Välj JPEG-mapp'))
        if path:
            self.conversion_destination.setText(path)

    def start_conversion(self):
        if self.conversion_worker and self.conversion_worker.isRunning():
            return
        files = [Path(self.conversion_list.item(i).text()) for i in range(self.conversion_list.count())]
        if not files or not self.conversion_destination.text().strip():
            self.show_message('information', 'Välj bilder', 'Välj bilder och målmapp först.')
            return
        destination = self.require_app_output(self.conversion_destination.text())
        if destination is None:
            return
        self.conversion_worker = ConversionWorker(files, destination, self.jpeg_quality.value(), self.conversion_metadata.isChecked())
        self.conversion_worker.message.connect(self.append_conversion_message)
        self.conversion_worker.message.connect(self.record)
        self.conversion_worker.progress.connect(lambda done, total: (self.conversion_progress.setMaximum(total), self.conversion_progress.setValue(done)))
        self.conversion_worker.finished.connect(self.conversion_finished)
        self.conversion_progress.setValue(0)
        self.convert_button.setEnabled(False)
        self.cancel_conversion_button.setEnabled(True)
        LOGGER.info('Konvertering startad: %d bilder till %s', len(files), self.conversion_destination.text())
        self.conversion_worker.start()

    def cancel_conversion(self):
        if self.conversion_worker:
            self.conversion_worker.cancelled = True
            LOGGER.info('Konvertering: avbrott begärt')
            self.cancel_conversion_button.setEnabled(False)

    def conversion_finished(self):
        self.convert_button.setEnabled(True)
        self.cancel_conversion_button.setEnabled(False)
        self.conversion_log.appendPlainText('Konverteringen avslutad.')
        LOGGER.info('Konvertering avslutad')

    def build_library_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        tab.setProperty('wideContent', True)
        self.library_tab = tab
        self.tabs.addTab(tab, 'Bildbibliotek')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Öppna en bildmapp och bläddra bland originalen. Redigering och komprimering skapar kopior; flytt till papperskorgen kräver bekräftelse.'))
        location = QtWidgets.QGridLayout()
        layout.addLayout(location)
        self.library_source = DropEdit()
        self.library_source.setText(str(self.ui_settings.value('libraryFolder', '')))
        self.library_source.setPlaceholderText('Bildmapp')
        location.addWidget(QtWidgets.QLabel('Bildmapp'), 0, 0)
        location.addWidget(self.library_source, 0, 1)
        self.library_open_button = QtWidgets.QPushButton('📂 Öppna bildmapp…')
        self.library_open_button.clicked.connect(self.choose_image_library)
        location.addWidget(self.library_open_button, 0, 2)
        self.library_refresh_button = QtWidgets.QPushButton('🔄 Uppdatera lista')
        self.library_refresh_button.clicked.connect(self.scan_image_library)
        location.addWidget(self.library_refresh_button, 0, 3)
        self.library_recursive = QtWidgets.QCheckBox('Inkludera undermappar')
        self.library_recursive.setChecked(self.ui_settings.value('libraryRecursive', True, type=bool))
        layout.addWidget(self.library_recursive)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.library_grid = QtWidgets.QListWidget()
        self.library_grid.setViewMode(QtWidgets.QListView.ViewMode.IconMode)
        self.library_grid.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.library_grid.setMovement(QtWidgets.QListView.Movement.Static)
        self.library_grid.setWrapping(True)
        self.library_grid.setWordWrap(True)
        self.library_grid.setIconSize(QtCore.QSize(144, 108))
        self.library_grid.setGridSize(QtCore.QSize(166, 148))
        self.library_grid.setMinimumWidth(230)
        self.library_grid.currentRowChanged.connect(self.show_library_image)
        self.library_grid.itemDoubleClicked.connect(lambda _item: self.show_library_fullscreen())
        splitter.addWidget(self.library_grid)

        preview_panel = QtWidgets.QWidget()
        preview_layout = QtWidgets.QVBoxLayout(preview_panel)
        self.library_preview = FitImageLabel()
        self.library_preview.setText('Välj en bild från listan.')
        self.library_preview.setStyleSheet('background: #0b1220; border-radius: 8px;')
        preview_layout.addWidget(self.library_preview, 1)
        self.library_image_info = QtWidgets.QLabel('')
        self.library_image_info.setWordWrap(True)
        preview_layout.addWidget(self.library_image_info)
        controls = QtWidgets.QHBoxLayout()
        self.library_previous_button = QtWidgets.QPushButton('Föregående')
        self.library_previous_button.setIcon(self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ArrowBack))
        self.library_previous_button.clicked.connect(lambda: self.step_library_image(-1))
        controls.addWidget(self.library_previous_button)
        self.library_next_button = QtWidgets.QPushButton('Nästa')
        self.library_next_button.setIcon(self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ArrowForward))
        self.library_next_button.clicked.connect(lambda: self.step_library_image(1))
        controls.addWidget(self.library_next_button)
        self.library_fullscreen_button = QtWidgets.QPushButton('Helskärm')
        self.library_fullscreen_button.clicked.connect(self.show_library_fullscreen)
        controls.addWidget(self.library_fullscreen_button)
        self.library_print_button = QtWidgets.QPushButton('Skriv ut…')
        self.library_print_button.clicked.connect(self.print_library_image)
        controls.addWidget(self.library_print_button)
        self.library_compare_button = QtWidgets.QPushButton('Före/efter…')
        self.library_compare_button.setToolTip('Visa originalet och en förbättrad version sida vid sida.')
        self.library_compare_button.clicked.connect(self.show_library_compare)
        controls.addWidget(self.library_compare_button)
        preview_layout.addLayout(controls)
        edit_controls = QtWidgets.QHBoxLayout()
        self.library_crop_button = QtWidgets.QPushButton('Beskär/redigera…')
        self.library_crop_button.setToolTip('Öppna den valda bilden i redigeraren. Beskärning sparas som en kopia.')
        self.library_crop_button.clicked.connect(self.edit_library_image)
        edit_controls.addWidget(self.library_crop_button)
        self.library_sharpen_button = QtWidgets.QPushButton('Skärpa upp…')
        self.library_sharpen_button.clicked.connect(self.sharpen_library_image)
        edit_controls.addWidget(self.library_sharpen_button)
        self.library_compress_button = QtWidgets.QPushButton('Minska filstorlek…')
        self.library_compress_button.clicked.connect(self.compress_library_image)
        edit_controls.addWidget(self.library_compress_button)
        self.library_delete_button = QtWidgets.QPushButton('Flytta till papperskorgen…')
        self.library_delete_button.setIcon(self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_TrashIcon))
        self.library_delete_button.clicked.connect(self.trash_library_image)
        edit_controls.addWidget(self.library_delete_button)
        preview_layout.addLayout(edit_controls)
        self.library_keep_exif = QtWidgets.QCheckBox('Bevara EXIF i komprimerad kopia (kan innehålla platsdata)')
        self.library_keep_exif.setChecked(self.ui_settings.value('libraryKeepExif', False, type=bool))
        self.library_keep_exif.toggled.connect(lambda checked: self.ui_settings.setValue('libraryKeepExif', checked))
        preview_layout.addWidget(self.library_keep_exif)
        splitter.addWidget(preview_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.splitterMoved.connect(self.schedule_library_thumbnail_batch)
        self.library_grid.verticalScrollBar().valueChanged.connect(self.schedule_library_thumbnail_batch)
        self.library_grid.horizontalScrollBar().valueChanged.connect(self.schedule_library_thumbnail_batch)
        layout.addWidget(splitter, 1)
        self.library_status = QtWidgets.QLabel('Bildformat som stöds: JPEG, PNG, WEBP, TIFF, BMP, GIF, SVG samt HEIC/HEIF/AVIF med pillow-heif.')
        self.library_status.setWordWrap(True)
        layout.addWidget(self.library_status)
        self.library_previous_button.setEnabled(False)
        self.library_next_button.setEnabled(False)
        self.library_fullscreen_button.setEnabled(False)
        self.library_print_button.setEnabled(False)
        for button in (self.library_crop_button, self.library_sharpen_button, self.library_compress_button, self.library_delete_button):
            button.setEnabled(False)

    def choose_image_library(self):
        start = self.library_source.text().strip() or str(Path.home())
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Öppna bildmapp…'), start)
        if folder:
            self.library_source.setText(folder)
            self.scan_image_library()

    def open_external_path(self, path, activate=True):
        candidate = Path(path).expanduser()
        if not candidate.exists() or not (candidate.is_dir() or candidate.suffix.lower() in ImageLibraryScanWorker.IMAGE_EXTENSIONS):
            if activate:
                self.show_from_system_tray()
            return False
        candidate = candidate.resolve()
        photo_mode_index = self.mode_combo.findData('photo')
        if photo_mode_index >= 0:
            self.mode_combo.setCurrentIndex(photo_mode_index)
        if candidate.is_dir():
            self.library_source.setText(str(candidate))
            self.library_pending_selection = None
        else:
            self.library_source.setText(str(candidate.parent))
            self.library_pending_selection = candidate
        self.tabs.setCurrentWidget(self.tab_wrappers[self.library_tab])
        self.scan_image_library()
        if activate:
            self.show_from_system_tray()
        return True

    def scan_image_library(self):
        raw_folder = self.library_source.text().strip()
        if not raw_folder:
            self.show_message('warning', 'Fel', 'Välj en giltig bildmapp.')
            return
        folder = Path(raw_folder).expanduser().resolve()
        if not folder.is_dir():
            self.show_message('warning', 'Fel', 'Välj en giltig bildmapp.')
            return
        if self.library_scan_worker and self.library_scan_worker.isRunning():
            return
        self.library_source.setText(str(folder))
        self.library_grid.clear()
        self.library_paths = []
        self.library_thumbnail_indices = []
        self.library_current_qimage = None
        self.library_preview.set_image(None)
        self.library_image_info.clear()
        self.library_status.setText(self.translated('Skannar bildmappen…'))
        self.library_open_button.setEnabled(False)
        self.library_refresh_button.setEnabled(False)
        self.library_scan_worker = ImageLibraryScanWorker(folder, self.library_recursive.isChecked(), register_modern_formats())
        self.library_scan_worker.scan_completed.connect(self.image_library_scan_finished)
        self.library_scan_worker.message.connect(self.append_library_message)
        self.library_scan_worker.start()

    @QtCore.pyqtSlot(str)
    def append_library_message(self, message):
        if message.startswith('Kunde inte läsa mappen:'):
            message = self.translated('Kunde inte läsa mappen:') + message.split(':', 1)[-1]
        self.library_status.setText(message)
        LOGGER.warning(message)

    def image_library_scan_finished(self, paths, cancelled):
        self.library_open_button.setEnabled(True)
        self.library_refresh_button.setEnabled(True)
        if cancelled:
            self.library_status.setText(self.translated('Skanningen avbröts.'))
            return
        self.library_paths = list(paths)
        self.library_grid.clear()
        if not self.library_paths:
            self.library_status.setText(self.translated('Inga bilder hittades.'))
            self.library_image_info.clear()
            return
        self.library_status.setText(self.translated('Bilder hittade: {count}').format(count=len(self.library_paths)))
        self.library_populate_cursor = 0
        self.library_thumbnail_indices = []
        self.populate_library_items_batch()
        LOGGER.info('Bildbibliotek öppnat: %s (%d bilder)', self.library_source.text(), len(self.library_paths))

    def populate_library_items_batch(self):
        stop = min(self.library_populate_cursor + 250, len(self.library_paths))
        for path in self.library_paths[self.library_populate_cursor:stop]:
            item = QtWidgets.QListWidgetItem(path.name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignBottom)
            self.library_grid.addItem(item)
        self.library_populate_cursor = stop
        if stop < len(self.library_paths):
            QtCore.QTimer.singleShot(1, self.populate_library_items_batch)
            return
        selected_row = 0
        if self.library_pending_selection is not None:
            selected_path = self.library_pending_selection
            self.library_pending_selection = None
            selected_row = next((index for index, path in enumerate(self.library_paths) if path.resolve() == selected_path), 0)
        self.library_grid.setCurrentRow(selected_row)
        QtCore.QTimer.singleShot(0, self.load_library_thumbnail_batch)

    def schedule_library_thumbnail_batch(self, *_args):
        if not self.library_thumbnail_timer_pending and self.library_paths:
            self.library_thumbnail_timer_pending = True
            QtCore.QTimer.singleShot(0, self.load_library_thumbnail_batch)

    def load_library_thumbnail_batch(self):
        self.library_thumbnail_timer_pending = False
        count = min(self.library_grid.count(), len(self.library_paths))
        if count == 0:
            return
        viewport = self.library_grid.viewport()
        first_item = self.library_grid.itemAt(QtCore.QPoint(2, 2))
        last_item = self.library_grid.itemAt(QtCore.QPoint(max(2, viewport.width() - 2), max(2, viewport.height() - 2)))
        start = self.library_grid.row(first_item) if first_item is not None else max(0, self.library_grid.currentRow())
        stop = self.library_grid.row(last_item) + 1 if last_item is not None else min(count, start + 24)
        if stop <= start:
            stop = min(count, start + 24)
        stop = min(count, max(stop, start + 1))
        thumbnail_role = QtCore.Qt.ItemDataRole.UserRole + 1
        processed = 0
        for index in range(start, stop):
            if processed >= 24:
                break
            item = self.library_grid.item(index)
            if item is None or item.data(thumbnail_role):
                continue
            path = self.library_paths[index]
            try:
                dpr = self.library_grid.devicePixelRatioF()
                qimage, _ = image_file_to_qimage(path, (round(144 * dpr), round(108 * dpr)))
                pixmap = QtGui.QPixmap.fromImage(qimage)
                pixmap.setDevicePixelRatio(dpr)
                item.setIcon(QtGui.QIcon(pixmap))
                item.setData(thumbnail_role, True)
                self.library_thumbnail_indices.append(index)
            except Exception as exc:
                item.setToolTip(f'{path}\n{exc}')
                item.setData(thumbnail_role, True)
            processed += 1

        # Keep a similar pixel-memory budget on high-DPI screens.
        thumbnail_limit = max(50, int(300 / max(1.0, self.library_grid.devicePixelRatioF()) ** 2))
        for _ in range(len(self.library_thumbnail_indices)):
            if len(self.library_thumbnail_indices) <= thumbnail_limit:
                break
            old_index = self.library_thumbnail_indices.pop(0)
            if start <= old_index < stop or old_index == self.library_grid.currentRow():
                self.library_thumbnail_indices.append(old_index)
                continue
            old_item = self.library_grid.item(old_index)
            if old_item is not None:
                old_item.setIcon(QtGui.QIcon())
                old_item.setData(thumbnail_role, False)

        needs_more = any(not self.library_grid.item(index).data(thumbnail_role) for index in range(start, stop) if self.library_grid.item(index) is not None)
        if needs_more:
            self.schedule_library_thumbnail_batch()

    def show_library_image(self, row):
        if not 0 <= row < len(self.library_paths):
            self.library_current_qimage = None
            self.library_preview.set_image(None)
            self.library_image_info.clear()
            self.library_previous_button.setEnabled(False)
            self.library_next_button.setEnabled(False)
            self.library_fullscreen_button.setEnabled(False)
            self.library_print_button.setEnabled(False)
            for button in (self.library_crop_button, self.library_sharpen_button, self.library_compress_button, self.library_delete_button):
                button.setEnabled(False)
            return
        path = self.library_paths[row]
        try:
            qimage, dimensions = image_file_to_qimage(path, (2400, 1800))
            self.library_current_qimage = qimage
            self.library_preview.set_image(qimage)
            self.library_image_info.setText(self.translated('Bild {current} av {total} · {name} · {width} × {height}').format(current=row + 1, total=len(self.library_paths), name=path.name, width=dimensions[0], height=dimensions[1]))
            self.library_previous_button.setEnabled(row > 0)
            self.library_next_button.setEnabled(row < len(self.library_paths) - 1)
            self.library_fullscreen_button.setEnabled(True)
            self.library_print_button.setEnabled(True)
            for button in (self.library_crop_button, self.library_sharpen_button, self.library_compress_button, self.library_delete_button):
                button.setEnabled(True)
        except Exception as exc:
            self.library_current_qimage = None
            self.library_preview.setText(f"{self.translated('Kunde inte visa bilden:')}\n{path.name}\n{exc}")
            self.library_image_info.setText(str(path))
            self.library_fullscreen_button.setEnabled(False)
            self.library_print_button.setEnabled(False)
            for button in (self.library_crop_button, self.library_sharpen_button, self.library_compress_button):
                button.setEnabled(False)
            self.library_delete_button.setEnabled(True)
            LOGGER.warning('Kunde inte läsa bild %s: %s', path, exc)

    def selected_library_path(self):
        row = self.library_grid.currentRow()
        if not 0 <= row < len(self.library_paths):
            self.show_message('information', 'Välj en bild', 'Välj en bild först.')
            return None
        return self.library_paths[row]

    def choose_library_save_mode(self, path, overwrite_extensions, title):
        copy_label = self.translated('Spara som ny kopia')
        overwrite_label = self.translated('Skriv över originalet')
        supported = path.suffix.lower() in overwrite_extensions
        choices = [copy_label, overwrite_label] if supported else [copy_label]
        prompt = self.translated('Välj hur bilden ska sparas')
        if not supported:
            prompt += '\n' + self.translated('Överskrivning stöds inte för detta format; spara som en kopia.')
        selected, accepted = QtWidgets.QInputDialog.getItem(self, self.translated(title), prompt, choices, 0, False)
        if not accepted:
            return None
        overwrite = supported and selected == overwrite_label
        if overwrite:
            answer = QtWidgets.QMessageBox.warning(
                self, self.translated('Bekräfta överskrivning'),
                self.translated('Skriva över {name}? Detta kan inte ångras.').format(name=path.name),
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return None
        return overwrite

    def temporary_image_output(self, target):
        descriptor, name = tempfile.mkstemp(prefix=f'.{target.stem}.mediaforge-', suffix=target.suffix, dir=target.parent)
        os.close(descriptor)
        return Path(name)

    def replace_image_if_unchanged(self, source, temporary, expected_stat):
        current_stat = source.stat()
        if current_stat.st_mtime_ns != expected_stat.st_mtime_ns or current_stat.st_size != expected_stat.st_size:
            raise RuntimeError(self.translated('Originalet ändrades under bearbetningen; ingen överskrivning gjordes.'))
        os.replace(temporary, source)

    def library_processing_source(self, path):
        register_modern_formats()
        if path.suffix.lower() != '.svg':
            return path
        qimage, _ = image_file_to_qimage(path)
        buffer = QtCore.QBuffer()
        if not buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError('Kunde inte förbereda SVG-bilden för redigering.')
        try:
            if not qimage.save(buffer, 'PNG'):
                raise RuntimeError('Kunde inte omvandla SVG-bilden till PNG.')
            import io
            return io.BytesIO(bytes(buffer.data()))
        finally:
            buffer.close()

    def confirm_library_static_image_operation(self, path):
        if path.suffix.lower() not in {'.gif', '.webp'}:
            return True
        try:
            with Image.open(path) as image:
                if getattr(image, 'n_frames', 1) <= 1:
                    return True
        except Exception:
            return True
        answer = QtWidgets.QMessageBox.warning(
            self, self.translated('Animerad bild'), self.translated('Den här åtgärden skapar en stillbild från den första bildrutan. Vill du fortsätta?'),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        return answer == QtWidgets.QMessageBox.StandardButton.Yes

    def edit_library_image(self):
        path = self.selected_library_path()
        if path is None or not self.confirm_library_static_image_operation(path):
            return
        try:
            source = self.library_processing_source(path)
            with Image.open(source) as image:
                self.editor_image = ImageOps.exif_transpose(image).copy()
            self.editor_source = path
            self.editor_history.clear()
            self.show_editor_image()
            editor_wrapper = self.tab_wrappers[self.editor_tab]
            editor_index = self.tabs.indexOf(editor_wrapper)
            if editor_index >= 0 and not self.tabs.isTabVisible(editor_index):
                self.set_user_tab_visible(str(editor_wrapper.property('tabVisibilityKey')), True)
            self.tabs.setCurrentWidget(editor_wrapper)
            self.append_main_log(f'Öppnade bildbiblioteksfoto i redigeraren: {path}')
            LOGGER.info('Image library opened in editor: %s', path)
        except Exception as exc:
            self.show_message('warning', 'Fel', str(exc))

    def sharpen_library_image(self):
        path = self.selected_library_path()
        if path is None or not self.confirm_library_static_image_operation(path):
            return
        strength, accepted = QtWidgets.QInputDialog.getInt(
            self, self.translated('Skärpa upp…'), self.translated('Skärpegrad (högre = skarpare)'), 45, 10, 100, 5)
        if not accepted:
            return
        suffix = path.suffix.lower()
        supported = {'.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.bmp'}
        overwrite = self.choose_library_save_mode(path, supported, 'Skärpa upp…')
        if overwrite is None:
            return
        output_suffix = suffix if suffix in supported else ('.png' if suffix == '.svg' else '.jpg')
        destination = OUTPUT_DIR / 'Images' / 'Sharpened'
        try:
            destination.mkdir(parents=True, exist_ok=True)
            original_stat = path.stat()
            target = self.temporary_image_output(path) if overwrite else destination / f'{path.stem}_sharpened{output_suffix}'
            if not overwrite and target.exists() and QtWidgets.QMessageBox.question(
                    self, self.translated('Skriv över?'), self.translated('Skriva över {path}?').format(path=target.name),
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.No) != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            enhance(self.library_processing_source(path), target, 1, strength, 0, 0, True, 95)
            if overwrite:
                self.replace_image_if_unchanged(path, target, original_stat)
                self.scan_image_library()
                message = self.translated('Originalet har skrivits över: {path}').format(path=path)
            else:
                message = self.translated('Kopia sparad: {path}').format(path=target)
            self.library_status.setText(message)
            self.append_main_log(message)
            LOGGER.info('Sharpened image %s: %s', 'overwritten' if overwrite else 'copy saved', path if overwrite else target)
            self.show_message('information', 'Klart', message)
        except Exception as exc:
            if 'target' in locals() and overwrite:
                target.unlink(missing_ok=True)
            LOGGER.exception('Sharpening image failed: %s', path)
            self.show_message('warning', 'Fel', str(exc))

    def compress_library_image(self):
        path = self.selected_library_path()
        if path is None or not self.confirm_library_static_image_operation(path):
            return
        formats = [self.translated('WebP (behåll transparens)'), self.translated('JPEG (vit bakgrund)')]
        selected, accepted = QtWidgets.QInputDialog.getItem(
            self, self.translated('Minska filstorlek…'), self.translated('Välj format för en komprimerad kopia'), formats, 0, False)
        if not accepted:
            return
        suffix = '.webp' if selected == formats[0] else '.jpg'
        overwrite_exts = {'.webp'} if suffix == '.webp' else {'.jpg', '.jpeg'}
        overwrite = self.choose_library_save_mode(path, overwrite_exts, 'Minska filstorlek…')
        if overwrite is None:
            return
        quality, accepted = QtWidgets.QInputDialog.getInt(
            self, self.translated('Minska filstorlek…'), self.translated('Kvalitet (lägre = mindre fil)'), 82, 40, 95, 1)
        if not accepted:
            return
        destination = OUTPUT_DIR / 'Images' / 'Compressed'
        try:
            destination.mkdir(parents=True, exist_ok=True)
            original_stat = path.stat()
            source_bytes = original_stat.st_size
            target = self.temporary_image_output(path) if overwrite else destination / f'{path.stem}_compressed{suffix}'
            if not overwrite and target.exists() and QtWidgets.QMessageBox.question(
                    self, self.translated('Skriv över?'), self.translated('Skriva över {path}?').format(path=target.name),
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.No) != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            enhance(self.library_processing_source(path), target, 1, 0, 0, 0,
                    self.library_keep_exif.isChecked(), quality)
            target_bytes = target.stat().st_size
            if path.stat().st_mtime_ns != original_stat.st_mtime_ns or path.stat().st_size != original_stat.st_size:
                raise RuntimeError(self.translated('Originalet ändrades under bearbetningen; ingen överskrivning gjordes.'))
            saved_bytes = source_bytes - target_bytes
            if saved_bytes <= 0:
                if overwrite:
                    target.unlink(missing_ok=True)
                    notice = self.translated('Originalet har inte ändrats och ingen kopia blev mindre.')
                else:
                    notice = self.translated('Den komprimerade kopian blev inte mindre än originalet. Originalet har inte ändrats; kopian finns i {path}.').format(path=target)
                self.show_message('information', 'Ingen storleksminskning', notice)
                return
            percent = 100.0 * saved_bytes / max(1, source_bytes)
            summary = self.translated('Kopian blev {percent:.1f}% mindre ({before} → {after}).').format(
                percent=percent, before=self.format_file_size(source_bytes), after=self.format_file_size(target_bytes))
            if overwrite:
                self.replace_image_if_unchanged(path, target, original_stat)
                self.scan_image_library()
                message = self.translated('Originalet har skrivits över: {path}').format(path=path) + ' ' + summary
                log_target = path
            else:
                message = summary + ' ' + str(target)
                log_target = target
            self.library_status.setText(message)
            self.append_main_log(message)
            LOGGER.info('Compressed image %s: %s (%d%% smaller)', 'overwritten' if overwrite else 'copy saved', log_target, round(percent))
            self.show_message('information', 'Klart', message)
        except Exception as exc:
            if 'target' in locals() and overwrite:
                target.unlink(missing_ok=True)
            LOGGER.exception('Image compression failed: %s', path)
            self.show_message('warning', 'Fel', str(exc))

    def trash_library_image(self):
        path = self.selected_library_path()
        if path is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self, self.translated('Flytta till papperskorgen?'),
            self.translated('Flytta {name} till systempapperskorgen? Originalet kan återställas därifrån.').format(name=path.name),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            move_to_system_trash(path)
            self.library_status.setText(self.translated('Bild flyttad till papperskorgen: {name}').format(name=path.name))
            LOGGER.info('Image library file moved to system trash: %s', path)
            self.scan_image_library()
        except Exception as exc:
            LOGGER.exception('Could not move selected library image to system trash: %s', path)
            self.show_message('warning', 'Kunde inte flytta bilden', str(exc))

    def format_file_size(self, size):
        units = ('B', 'KB', 'MB', 'GB')
        value = float(size)
        for unit in units:
            if value < 1024 or unit == units[-1]:
                return f'{value:.1f} {unit}'
            value /= 1024

    def step_library_image(self, amount):
        row = self.library_grid.currentRow()
        if self.library_paths:
            self.library_grid.setCurrentRow(max(0, min(len(self.library_paths) - 1, row + amount)))

    def show_library_fullscreen(self):
        row = self.library_grid.currentRow()
        if 0 <= row < len(self.library_paths):
            FullScreenImageViewer(self.library_paths, row, self).exec()

    def show_library_compare(self):
        row = self.library_grid.currentRow()
        if not 0 <= row < len(self.library_paths):
            self.show_message('information', 'Välj en bild', 'Välj en bild först.')
            return
        path = self.library_paths[row]
        dialog = QtWidgets.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(self.translated('Före/efter-jämförelse'))
        screen = dialog.screen() or QtWidgets.QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else QtCore.QRect(0, 0, 1280, 800)
        dialog.resize(min(1000, available.width()), min(700, available.height()))
        layout = QtWidgets.QVBoxLayout(dialog)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        def comparison_panel(title):
            panel = QtWidgets.QWidget()
            panel_layout = QtWidgets.QVBoxLayout(panel)
            panel_layout.setContentsMargins(0, 0, 0, 0)
            heading = QtWidgets.QLabel(self.translated(title))
            heading.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            panel_layout.addWidget(heading)
            image_label = FitImageLabel()
            image_label.setStyleSheet('background: #0b1220; border-radius: 8px;')
            panel_layout.addWidget(image_label, 1)
            splitter.addWidget(panel)
            return image_label
        before_label = comparison_panel('Före (original)')
        after_label = comparison_panel('Efter (förbättrad)')
        layout.addWidget(splitter, 1)
        info = QtWidgets.QLabel(path.name + '\n' + self.translated('Förhandsvisning med aktuell skärpa, färg och klarhet; export kan skilja sig i full storlek.'))
        info.setWordWrap(True)
        layout.addWidget(info)
        close_button = QtWidgets.QPushButton(self.translated('Stäng'))
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button)
        # Bounded previews are processed in a worker; closing the dialog never
        # cancels or destroys a running thread, and its signals disconnect when
        # the labels are deleted. The real export is still full resolution.
        dpr = screen.devicePixelRatio() if screen else 1.0
        limit = (min(2400, max(1, round(available.width() * dpr))),
                 min(1800, max(1, round(available.height() * dpr))))
        worker = ComparePreviewWorker(path, limit, self.sliders['Skärpa'].value(),
                                      self.sliders['Färgstyrka'].value(),
                                      self.sliders['Klarhet/kontrast'].value(), QtWidgets.QApplication.instance())
        QtWidgets.QApplication.instance().aboutToQuit.connect(worker.wait)
        worker.original_ready.connect(before_label.set_image)
        worker.enhanced_ready.connect(after_label.set_image)
        worker.failed.connect(after_label.setText)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        dialog.exec()

    def print_library_image(self):
        row = self.library_grid.currentRow()
        if not 0 <= row < len(self.library_paths):
            self.show_message('information', 'Välj en bild', 'Välj en bild först.')
            return
        path = self.library_paths[row]
        try:
            qimage, _ = image_file_to_qimage(path)
        except Exception as exc:
            self.show_message('warning', 'Fel', str(exc))
            return
        printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.PrinterMode.HighResolution)
        printer.setDocName(path.name)
        orientation = QtGui.QPageLayout.Orientation.Landscape if qimage.width() > qimage.height() else QtGui.QPageLayout.Orientation.Portrait
        printer.setPageOrientation(orientation)
        dialog = QtPrintSupport.QPrintDialog(printer, self)
        dialog.setWindowTitle(self.translated('Skriv ut…'))
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            self.library_status.setText(self.translated('Utskrift avbruten.'))
            return
        painter = QtGui.QPainter()
        try:
            if not painter.begin(printer):
                raise RuntimeError(self.translated('Kunde inte starta vald skrivare.'))
            page = printer.pageLayout().paintRectPixels(printer.resolution())
            fitted = qimage.size().scaled(page.size(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
            target = QtCore.QRect(page.x() + (page.width() - fitted.width()) // 2, page.y() + (page.height() - fitted.height()) // 2, fitted.width(), fitted.height())
            painter.drawImage(target, qimage)
            painter.end()
            self.library_status.setText(self.translated('Skickat till skrivaren: {name}').format(name=path.name))
            LOGGER.info('Foto skickat till utskrift: %s', path)
        except Exception as exc:
            if painter.isActive():
                painter.end()
            self.library_status.setText(f"{self.translated('Kunde inte skriva ut bilden:')} {exc}")
            self.show_message('warning', 'Fel', str(exc))

    def build_editor_tab(self):
        tab = QtWidgets.QWidget()
        tab.setProperty('mediaMode', 'photo')
        tab.setProperty('wideContent', True)
        self.editor_tab = tab
        self.tabs.addTab(tab, 'Fotoredigerare')
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(QtWidgets.QLabel('Öppna ett foto. Dra över förhandsvisningen för att markera ett område att beskära, korrigera röda ögon eller sudda ut.'))
        self.canvas = PhotoCanvas()
        layout.addWidget(self.canvas, 1)
        row = QtWidgets.QHBoxLayout()
        layout.addLayout(row)
        for text, action in [('Öppna foto…', self.open_editor), ('↶ Rotera vänster', lambda: self.rotate_editor(90)), ('↷ Rotera höger', lambda: self.rotate_editor(-90)), ('Klipp markering', self.crop_editor), ('Ångra', self.undo_editor), ('Spara kopia…', self.save_editor)]:
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(action)
            row.addWidget(button)
        correction_row = QtWidgets.QHBoxLayout()
        self.editor_angle_label = QtWidgets.QLabel('Räta upp (grader)')
        correction_row.addWidget(self.editor_angle_label)
        self.editor_angle = QtWidgets.QDoubleSpinBox()
        self.editor_angle.setRange(-15.0, 15.0)
        self.editor_angle.setDecimals(1)
        self.editor_angle.setSingleStep(0.1)
        self.editor_angle.setSuffix('°')
        self.editor_angle.setToolTip('Positiva värden roterar moturs; negativa värden roterar medurs.')
        self.editor_angle.setAccessibleDescription(self.editor_angle.toolTip())
        correction_row.addWidget(self.editor_angle)
        straighten_button = QtWidgets.QPushButton('Räta upp')
        straighten_button.clicked.connect(self.straighten_editor)
        correction_row.addWidget(straighten_button)
        red_eye_button = QtWidgets.QPushButton('Ta bort röda ögon i markering')
        red_eye_button.clicked.connect(self.red_eye_editor)
        correction_row.addWidget(red_eye_button)
        blur_button = QtWidgets.QPushButton('Gör markering suddig (valfritt)')
        blur_button.clicked.connect(self.blur_editor_selection)
        correction_row.addWidget(blur_button)
        layout.addLayout(correction_row)
        layout.addWidget(QtWidgets.QLabel('Röda ögon och suddning kräver en markerad del av bilden. Spara kopia använder inställningarna från Bildförbättring; originalet påverkas inte.'))

    def show_editor_image(self):
        self.canvas.set_image(self.editor_image)

    def open_editor(self):
        register_modern_formats()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, self.translated('Öppna foto'), '', 'Bilder (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp *.gif *.heic *.heif *.avif)')
        if not path:
            return
        try:
            with Image.open(path) as source:
                self.editor_image = ImageOps.exif_transpose(source).copy()
            self.editor_source = Path(path)
            self.editor_history.clear()
            self.show_editor_image()
            self.append_main_log(f'Öppnade foto: {path}')
            LOGGER.info('Fotoredigerare öppnade: %s', path)
        except Exception as exc:
            self.show_message('warning', 'Fel', str(exc))

    def rotate_editor(self, angle):
        if self.editor_image is None:
            return
        self.editor_history.append(self.editor_image)
        self.editor_image = self.editor_image.rotate(angle, expand=True)
        LOGGER.info('Foto roterat %s grader: %s', angle, self.editor_source)
        self.show_editor_image()

    def straighten_editor(self):
        if self.editor_image is None:
            self.show_message('information', 'Välj foto', 'Öppna ett foto först.')
            return
        angle = self.editor_angle.value()
        if abs(angle) < 0.05:
            self.show_message('information', 'Räta upp', 'Ange en vinkel som inte är noll.')
            return
        try:
            self.editor_history.append(self.editor_image.copy())
            self.editor_image = straighten_photo(self.editor_image, angle)
            self.show_editor_image()
            self.append_main_log(self.translated('Horisonten justerad {angle}°:').format(angle=f'{angle:g}') + f' {self.editor_source}')
            LOGGER.info('Horizon correction %.1f degrees: %s', angle, self.editor_source)
        except Exception as exc:
            if self.editor_history:
                self.editor_history.pop()
            self.show_message('warning', 'Fel', str(exc))

    def red_eye_editor(self):
        if self.editor_image is None:
            self.show_message('information', 'Välj foto', 'Öppna ett foto först.')
            return
        box = self.canvas.crop_box()
        if box is None:
            self.show_message('information', 'Röda ögon', self.translated('Markera ett litet område runt de röda ögonen.'))
            return
        try:
            self.editor_history.append(self.editor_image.copy())
            self.editor_image, corrected = remove_red_eye_region(self.editor_image, box)
            self.show_editor_image()
            self.append_main_log(self.translated('Röda ögon korrigerade:') + f' {corrected} px · {self.editor_source}')
            LOGGER.info('Red-eye correction changed %d pixels in %s', corrected, self.editor_source)
        except Exception as exc:
            if self.editor_history:
                self.editor_history.pop()
            self.show_message('information', 'Röda ögon', str(exc))

    def blur_editor_selection(self):
        if self.editor_image is None:
            self.show_message('information', 'Välj foto', 'Öppna ett foto först.')
            return
        box = self.canvas.crop_box()
        if box is None:
            self.show_message('information', 'Suddning', self.translated('Markera området som ska suddas ut.'))
            return
        try:
            self.editor_history.append(self.editor_image.copy())
            self.editor_image = blur_photo_region(self.editor_image, box)
            self.show_editor_image()
            self.append_main_log(self.translated('Område suddat ut:') + f' {box} · {self.editor_source}')
            LOGGER.info('Blurred selected region %s in %s', box, self.editor_source)
        except Exception as exc:
            if self.editor_history:
                self.editor_history.pop()
            self.show_message('warning', 'Fel', str(exc))

    def crop_editor(self):
        if self.editor_image is None:
            return
        box = self.canvas.crop_box()
        if box is None:
            self.show_message('information', 'Klipp', 'Dra en tydlig markering på bilden först.')
            return
        self.editor_history.append(self.editor_image)
        self.editor_image = self.editor_image.crop(box)
        LOGGER.info('Foto beskuret: %s, område %s', self.editor_source, box)
        self.show_editor_image()

    def undo_editor(self):
        if self.editor_history:
            self.editor_image = self.editor_history.pop()
            LOGGER.info('Ångra fotoredigering: %s', self.editor_source)
            self.show_editor_image()

    def save_editor(self):
        if self.editor_image is None:
            self.show_message('information', 'Välj foto', 'Öppna ett foto först.')
            return
        source = self.editor_source
        if source is None:
            self.show_message('warning', 'Fel', self.translated('Ingen originalfil är vald.'))
            return
        overwrite = self.choose_library_save_mode(source, {'.png', '.jpg', '.jpeg', '.webp', '.tif', '.tiff', '.bmp'}, 'Spara redigerad kopia')
        if overwrite is None:
            return
        if overwrite:
            target = self.temporary_image_output(source)
        else:
            editor_output = OUTPUT_DIR / 'Images' / 'Edited'
            editor_output.mkdir(parents=True, exist_ok=True)
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, self.translated('Spara redigerad kopia'),
                str(editor_output / (source.stem + '_edited.png')),
                'PNG (*.png);;JPEG (*.jpg);;WEBP (*.webp)')
            if not path:
                return
            target = self.require_app_output(path)
            if target is None:
                return
            if target.resolve() == source.resolve():
                self.show_message('warning', 'Original', 'Välj ett annat filnamn så originalet inte skrivs över.')
                return
            if target.suffix.lower() not in {'.png', '.jpg', '.webp'}:
                target = target.with_suffix('.png')
            if target.exists() and self.show_message('question', 'Skriv över?', f'Skriva över {target}?') != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        try:
            original_stat = source.stat()
            import io
            buffer = io.BytesIO()
            self.editor_image.save(buffer, format='PNG')
            buffer.seek(0)
            enhance(buffer, target, self.factor.currentIndex() + 1, self.sliders['Skärpa'].value(),
                    self.sliders['Färgstyrka'].value(), self.sliders['Klarhet/kontrast'].value(), False)
            if overwrite:
                self.replace_image_if_unchanged(source, target, original_stat)
                message = self.translated('Originalet har skrivits över: {path}').format(path=source)
            else:
                message = self.translated('Kopia sparad: {path}').format(path=target)
            self.append_main_log(message)
            LOGGER.info('Edited image %s: %s', 'overwritten' if overwrite else 'copy saved', source if overwrite else target)
            self.show_message('information', 'Klart', message)
        except Exception as exc:
            if overwrite:
                target.unlink(missing_ok=True)
            self.show_message('warning', 'Fel', str(exc))

    def toggle_theme(self):
        self.dark = not self.dark
        self.ui_settings.setValue('darkTheme', self.dark)
        self.ui_settings.sync()
        self.apply_theme()

    def apply_theme(self):
        if self.dark:
            c = dict(bg='#0d1424', panel='#16213a', field='#1c2a47', border='#2c3f61', text='#edf2fa', muted='#9db1cc', accent='#14b8a6', hover='#0d9488', accent_soft='rgba(20,184,166,0.16)')
        else:
            c = dict(bg='#edf1f8', panel='#ffffff', field='#f5f8fd', border='#c3d0e2', text='#152238', muted='#4c5f7d', accent='#0d9488', hover='#0f766e', accent_soft='rgba(13,148,136,0.10)')
        c['font_size'] = self.ui_font_size
        c['hero_size'] = self.ui_font_size + 8
        c['subtitle_size'] = max(10, self.ui_font_size - 2)
        self.setStyleSheet('''
            QMainWindow, QWidget {background:%(bg)s; color:%(text)s; font-family:"Segoe UI Variable","Segoe UI",-apple-system,"Helvetica Neue",Arial,sans-serif; font-size:%(font_size)spx}
            QLabel#heroTitle {font-size:%(hero_size)spx; font-weight:800; letter-spacing:0.4px; color:%(text)s}
            QLabel#subtitle {font-size:%(subtitle_size)spx; color:%(muted)s}
            QTabWidget::pane {border:1px solid %(border)s; border-radius:12px; background:%(panel)s}
            QGroupBox {border:1px solid %(border)s; border-radius:12px; background:%(panel)s; font-weight:700; margin-top:12px; padding:12px}
            QGroupBox::title {subcontrol-origin:margin; left:14px; padding:0 6px; color:%(text)s}
            QFrame#toolbarPanel {background:%(panel)s; border:1px solid %(border)s; border-radius:12px}
            QTabBar::tab {background:%(panel)s; color:%(muted)s; border:1px solid %(border)s; border-bottom:0; padding:10px 14px; margin-right:4px; border-top-left-radius:10px; border-top-right-radius:10px; font-weight:600}
            QTabBar::tab:hover:!selected {border-color:%(accent)s; color:%(text)s; background:%(accent_soft)s}
            QTabBar::tab:selected {background:%(accent)s; color:white; font-weight:700; border-color:%(accent)s}
            QTabBar::tab:!selected {margin-top:6px}
            QHeaderView::section {background:%(panel)s; color:%(text)s; padding:7px; border:0; border-right:1px solid %(border)s; border-bottom:1px solid %(border)s; font-weight:700}
            QTableWidget, QTreeView {background:%(field)s; color:%(text)s; alternate-background-color:%(panel)s; gridline-color:%(border)s; selection-background-color:%(accent)s; selection-color:white}
            QLineEdit,QPlainTextEdit,QListWidget,QDateTimeEdit,QSpinBox,QComboBox {background:%(field)s; color:%(text)s; border:1px solid %(border)s; border-radius:8px; padding:7px 9px; selection-background-color:%(accent)s; selection-color:white}
            QLineEdit:focus,QPlainTextEdit:focus,QComboBox:focus,QSpinBox:focus {border:2px solid %(accent)s; padding:6px 8px}
            QLineEdit:disabled,QPlainTextEdit:disabled {color:%(muted)s}
            QPushButton {background:%(accent)s; color:white; border:0; border-radius:9px; padding:8px 14px; font-weight:600; min-height:22px}
            QPushButton:hover {background:%(hover)s}
            QPushButton:pressed {padding:9px 13px 7px 15px}
            QPushButton:disabled {background:%(border)s; color:%(muted)s}
            QPushButton:focus {outline:2px solid %(accent)s; outline-offset:1px}
            QProgressBar {background:%(field)s; border:1px solid %(border)s; border-radius:6px; text-align:center; min-height:16px}
            QProgressBar::chunk {background:%(accent)s; border-radius:5px}
            QCheckBox {spacing:8px}
            QCheckBox::indicator {width:16px; height:16px; border-radius:4px; border:1px solid %(border)s; background:%(field)s}
            QCheckBox::indicator:checked {background:%(accent)s; border:1px solid %(accent)s}
            QScrollBar:vertical {background:transparent; width:12px; margin:0}
            QScrollBar::handle:vertical {background:%(border)s; border-radius:6px; min-height:28px}
            QScrollBar::handle:vertical:hover {background:%(muted)s}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}
            QScrollBar:horizontal {background:transparent; height:12px; margin:0}
            QScrollBar::handle:horizontal {background:%(border)s; border-radius:6px; min-width:28px}
            QScrollBar::handle:horizontal:hover {background:%(muted)s}
            QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {width:0}
            QMenu {background:%(panel)s; color:%(text)s; border:1px solid %(border)s; border-radius:10px; padding:6px}
            QMenu::item {padding:7px 26px 7px 22px; border-radius:6px}
            QMenu::item:selected {background:%(accent)s; color:white}
            QMenu::separator {height:1px; background:%(border)s; margin:5px 10px}
            QToolTip {background:%(panel)s; color:%(text)s; border:1px solid %(border)s; border-radius:6px; padding:5px 8px}
        ''' % c)
        if hasattr(self, 'theme_action'):
            self.theme_action.setChecked(self.dark)

    def toggle_folder_watch(self, enabled):
        if not enabled:
            self.folder_watch_poll.stop()
            self.folder_watch_debounce.stop()
            watched = self.folder_watch.directories()
            if watched:
                self.folder_watch.removePaths(watched)
            self.watched_folder_root = None
            self.watched_folder_snapshot.clear()
            self.watched_folder_pending.clear()
            self.append_main_log(self.translated('Bevakningen av källmappen är avstängd.'))
            return
        source_text = self.source.text().strip()
        root = Path(source_text).expanduser().resolve() if source_text else None
        if root is None or not root.is_dir():
            self.watch_folder_checkbox.blockSignals(True)
            self.watch_folder_checkbox.setChecked(False)
            self.watch_folder_checkbox.blockSignals(False)
            self.show_message('warning', 'Ogiltig mapp', self.translated('Välj en giltig källmapp innan du aktiverar bevakning.'))
            return
        self.watched_folder_root = root
        self.watched_folder_snapshot = self.snapshot_watched_folder(root)
        self.watched_folder_pending.clear()
        self.refresh_watched_directories()
        self.folder_watch_poll.start()
        self.append_main_log(self.translated('MediaForge bevakar källmappen. Nya filer bearbetas aldrig utan bekräftelse.') + f' {root}')
        LOGGER.info('Folder watch enabled for %s', root)

    def snapshot_watched_folder(self, root):
        paths = root.rglob('*') if self.recursive.isChecked() else root.iterdir()
        snapshot = {}
        try:
            archive = Path(self.archive.text()).expanduser().resolve() if self.archive.text().strip() else None
            for path in paths:
                try:
                    if not path.is_file() or path.suffix.lower() not in MEDIA:
                        continue
                    relative = path.relative_to(root)
                    if any(part.startswith('.') for part in relative.parts):
                        continue
                    if archive is not None and archive in (path, *path.parents):
                        continue
                    if self.output_mode.currentData() == 'same_folder' and path.stem.lower().endswith('_rensad'):
                        continue
                    stat_result = path.stat()
                    snapshot[path] = (stat_result.st_size, stat_result.st_mtime_ns)
                except OSError:
                    continue
        except OSError as exc:
            LOGGER.warning('Could not scan watched folder %s: %s', root, exc)
        return snapshot

    def refresh_watched_directories(self):
        root = self.watched_folder_root
        if root is None or not root.is_dir():
            return
        directories = [root]
        if self.recursive.isChecked():
            try:
                directories.extend(path for path in root.rglob('*') if path.is_dir() and not any(part.startswith('.') for part in path.relative_to(root).parts))
            except OSError as exc:
                LOGGER.warning('Could not enumerate watched subfolders: %s', exc)
        desired = {str(path) for path in directories if path.is_dir()}
        existing = set(self.folder_watch.directories())
        stale = list(existing - desired)
        if stale:
            self.folder_watch.removePaths(stale)
        missing = sorted(desired - existing)
        failed = self.folder_watch.addPaths(missing) if missing else []
        if failed:
            LOGGER.warning('Could not watch %d directories; periodic scanning remains enabled', len(failed))

    def schedule_folder_watch_scan(self, *_args):
        if self.watch_folder_checkbox.isChecked():
            self.folder_watch_debounce.start(700)

    def scan_watched_folder(self):
        if not self.watch_folder_checkbox.isChecked() or self.watched_folder_root is None:
            return
        if self.worker and self.worker.isRunning():
            self.folder_watch_debounce.start(2000)
            return
        try:
            current_root = Path(self.source.text()).expanduser().resolve()
        except OSError:
            current_root = None
        if current_root != self.watched_folder_root:
            self.watch_folder_checkbox.setChecked(False)
            self.show_message('information', 'Mappbevakning', self.translated('Bevakningen av källmappen är avstängd.'))
            return
        if not self.watched_folder_root.is_dir():
            self.watch_folder_checkbox.setChecked(False)
            self.show_message('warning', 'Mappbevakning', 'Den bevakade källmappen finns inte längre.')
            return
        self.refresh_watched_directories()
        current = self.snapshot_watched_folder(self.watched_folder_root)
        new_files = []
        for path, signature in current.items():
            if path in self.watched_folder_snapshot:
                self.watched_folder_snapshot[path] = signature
                self.watched_folder_pending.pop(path, None)
            elif self.watched_folder_pending.get(path) == signature:
                new_files.append(path)
                self.watched_folder_snapshot[path] = signature
                self.watched_folder_pending.pop(path, None)
            else:
                self.watched_folder_pending[path] = signature
        for path in list(self.watched_folder_snapshot):
            if path not in current:
                self.watched_folder_snapshot.pop(path, None)
                self.watched_folder_pending.pop(path, None)
        for path in list(self.watched_folder_pending):
            if path not in current:
                self.watched_folder_pending.pop(path, None)
        if self.watched_folder_pending:
            self.folder_watch_debounce.start(1500)
        if not new_files:
            return
        prompt = self.translated('Hittade {count} nya mediefiler i den bevakade mappen. Vill du bearbeta bara dessa filer nu?').format(count=len(new_files))
        if QtWidgets.QMessageBox.question(
            self, self.translated('Nya filer hittades'), prompt,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        ) == QtWidgets.QMessageBox.StandardButton.Yes:
            self.start(only_files=new_files)

    def browse(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Välj källmapp'))
        if path:
            self.source.setText(path)

    def browse_archive(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, self.translated('Välj arkivmapp'))
        if path:
            self.archive.setText(path)

    def diagnostic_summary(self):
        pyqt_version = getattr(QtCore, 'PYQT_VERSION_STR', 'unknown')
        entries = [
            f"{self.translated('Appversion')}: {APP_VERSION}",
            f"{self.translated('Operativsystem')}: {platform.system()} {platform.release()}",
            f"{self.translated('Python')}: {platform.python_version()}",
            f"{self.translated('Qt')}: PyQt {pyqt_version} / Qt {QtCore.qVersion()}",
        ]
        for name, finder in (('FFmpeg', find_ffmpeg), ('ExifTool', find_exiftool)):
            state = self.translated('Tillgänglig') if finder() else self.translated('Saknas')
            entries.append(f'{name}: {state}')
        return '\n'.join(entries)

    def show_guided_tutorial(self):
        wizard = QtWidgets.QWizard(self)
        wizard.setWindowTitle(self.translated('Interaktiv guide…'))
        wizard.setWindowIcon(self.brand)
        wizard.setMinimumWidth(520)
        wizard.setWizardStyle(QtWidgets.QWizard.WizardStyle.ModernStyle)
        steps = [
            ('Välkommen till MediaForge', 'Guiden visar hur du hittar ett verktyg, väljer material och följer ett jobb. Den startar inget jobb och ändrar inga filer.', None),
            ('Välj arbetsläge och verktyg', 'Välj Foto, Video eller Alla högst upp. Flikar kan visas och döljas från Visa → Flikar.', 'tool'),
            ('Välj indata och utdata', 'Välj en fil eller mapp och granska målplatsen. Kontrollera att det finns tillräckligt med utrymme innan ett stort jobb.', None),
            ('Granska inställningar och starta', 'Kontrollera format, kvalitet och metadataalternativ. Kör ett litet jobb först om du är osäker på resultatet.', None),
            ('Följ resultatet och kontrollera loggen', 'Följ förloppet och läs aktivitetsloggen. Fel visar ofta ett förslag på nästa steg; avbrutna original ska förbli orörda.', None),
        ]
        for index, (title, body, special) in enumerate(steps):
            page = QtWidgets.QWizardPage()
            page.setTitle(self.translated(title))
            page.setSubTitle(self.translated('Guide steg {current} av {total}').format(current=index + 1, total=len(steps)))
            page_layout = QtWidgets.QVBoxLayout(page)
            description = QtWidgets.QLabel(self.translated(body))
            description.setWordWrap(True)
            page_layout.addWidget(description)
            if special == 'tool':
                tool_row = QtWidgets.QHBoxLayout()
                tool_combo = QtWidgets.QComboBox()
                for tab_index in range(self.tabs.count()):
                    if self.tabs.isTabVisible(tab_index):
                        tool_combo.addItem(self.tabs.tabText(tab_index), tab_index)
                tool_row.addWidget(tool_combo, 1)
                open_tool = QtWidgets.QPushButton(self.translated('Öppna valt verktyg'))
                open_tool.clicked.connect(lambda _checked=False, combo=tool_combo: self.tabs.setCurrentIndex(combo.currentData()))
                tool_row.addWidget(open_tool)
                page_layout.addLayout(tool_row)
            page_layout.addStretch()
            wizard.addPage(page)
        wizard.setButtonText(QtWidgets.QWizard.WizardButton.FinishButton, self.translated('Stäng guiden'))
        wizard.exec()

    def show_shortcuts_dialog(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Tangentbordsgenvägar'))
        dialog.setWindowIcon(self.brand)
        dialog.setMinimumSize(480, 380)
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 16)
        heading = QtWidgets.QLabel(self.translated('Tangentbordsgenvägar'))
        heading.setStyleSheet('font-size:17px;font-weight:700')
        layout.addWidget(heading)
        intro = QtWidgets.QLabel(self.translated('Dessa genvägar fungerar i hela appen.'))
        intro.setStyleSheet('color:#627487')
        layout.addWidget(intro)
        table = QtWidgets.QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([self.translated('Genväg'), self.translated('Åtgärd')])
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        mod = '⌘' if sys.platform == 'darwin' else 'Ctrl'
        rows = [
            (f'{mod}+O', self.translated('Välj källmapp')),
            (f'{mod}+Shift+O', self.translated('Välj arkivmapp')),
            (f'{mod}+Enter', self.translated('Starta mappjobbet')),
            (f'{mod}+Q', self.translated('Avsluta MediaForge')),
            ('Ctrl+Tab / Ctrl+Shift+Tab', self.translated('Växla flik')),
            (f'{mod}+1–9', self.translated('Välj en av de första nio synliga flikarna')),
            ('F1', self.translated('Hjälp och support')),
            ('Ctrl+?', self.translated('Visa denna lista')),
        ]
        table.setRowCount(len(rows))
        for index, (shortcut, action) in enumerate(rows):
            key_item = QtWidgets.QTableWidgetItem(shortcut)
            key_item.setFont(QtGui.QFont('Segoe UI', 10, QtGui.QFont.Weight.Bold))
            table.setItem(index, 0, key_item)
            table.setItem(index, 1, QtWidgets.QTableWidgetItem(action))
        table.resizeColumnsToContents()
        layout.addWidget(table, 1)
        close_button = QtWidgets.QPushButton(self.translated('Stäng'))
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button, alignment=QtCore.Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        LOGGER.info('Keyboard shortcuts dialog opened')

    def open_support_page(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(self.translated('Hjälp och support'))
        dialog.setWindowIcon(self.brand)
        dialog.setMinimumSize(620, 520)
        layout = QtWidgets.QVBoxLayout(dialog)
        heading = QtWidgets.QLabel(self.translated('Support för MediaForge'))
        heading.setStyleSheet('font-size:18px;font-weight:700')
        layout.addWidget(heading)
        help_search = QtWidgets.QLineEdit()
        help_search.setPlaceholderText(self.translated('Sök i hjälpen…'))
        help_search.setAccessibleName(self.translated('Sök i hjälpen…'))
        layout.addWidget(help_search)
        quick_help = QtWidgets.QGroupBox(self.translated('Snabbhjälp'))
        help_layout = QtWidgets.QVBoxLayout(quick_help)
        help_labels = []
        for title, text in (
            ('Kom igång', 'MediaForge behöver systemets Python 3.10 eller senare. Appen installerar inte en egen Python-runtime.'),
            ('Krav och verktyg', 'Video, bildspel och ljudverktyg behöver FFmpeg. Bred metadatahantering fungerar bäst med ExifTool.'),
            ('Tangentbordsgenvägar', self.translated('{modifier}+O väljer källmapp; {modifier}+Shift+O väljer arkivmapp; {modifier}+Enter startar mappjobbet; F1 öppnar hjälp; {modifier}+Q avslutar. Ctrl+Tab och Ctrl+Shift+Tab växlar flik. {modifier}+1–9 väljer en av de första nio synliga flikarna.').format(modifier='⌘' if sys.platform == 'darwin' else 'Ctrl')),
            ('Loggar och integritet', 'Fellogg finns under Logs/errors.log. Läs igenom loggarna innan du delar dem; de kan innehålla filvägar och annons-ID:n.'),
        ):
            label = QtWidgets.QLabel(f'<b>{self.translated(title)}</b><br>{self.translated(text)}')
            label.setWordWrap(True)
            label.setTextFormat(QtCore.Qt.TextFormat.RichText)
            label.setProperty('_mediaforgeHelpSearchText', f'{title} {text} {self.translated(title)} {self.translated(text)}'.casefold())
            help_layout.addWidget(label)
            help_labels.append(label)
        no_help_match = QtWidgets.QLabel(self.translated('Ingen hjälptext matchar sökningen.'))
        no_help_match.hide()
        help_layout.addWidget(no_help_match)
        def filter_help(query):
            query = query.strip().casefold()
            visible_count = 0
            for label in help_labels:
                matches = not query or query in label.property('_mediaforgeHelpSearchText')
                label.setVisible(matches)
                visible_count += bool(matches)
            no_help_match.setVisible(bool(query) and not visible_count)
        help_search.textChanged.connect(filter_help)
        layout.addWidget(quick_help)
        diagnostics_group = QtWidgets.QGroupBox(self.translated('Kopiera diagnostik för support'))
        diagnostics_layout = QtWidgets.QVBoxLayout(diagnostics_group)
        privacy_note = QtWidgets.QLabel(self.translated('Diagnostik innehåller bara versions- och miljöinformation, inte dina filer eller logginnehåll.'))
        privacy_note.setWordWrap(True)
        diagnostics_layout.addWidget(privacy_note)
        diagnostic_view = QtWidgets.QPlainTextEdit(self.diagnostic_summary())
        diagnostic_view.setReadOnly(True)
        diagnostic_view.setMaximumHeight(130)
        diagnostics_layout.addWidget(diagnostic_view)
        layout.addWidget(diagnostics_group)
        buttons = QtWidgets.QHBoxLayout()
        tutorial = QtWidgets.QPushButton(self.translated('Interaktiv guide…'))
        tutorial.clicked.connect(self.show_guided_tutorial)
        buttons.addWidget(tutorial)
        open_log = QtWidgets.QPushButton(self.translated('Öppna fellogg'))
        open_log.clicked.connect(self.open_error_log)
        buttons.addWidget(open_log)
        copy_diagnostics = QtWidgets.QPushButton(self.translated('Kopiera diagnostik'))
        copy_diagnostics.clicked.connect(lambda: self.copy_diagnostics(dialog))
        buttons.addWidget(copy_diagnostics)
        support = QtWidgets.QPushButton(self.translated('Öppna GitHub-support'))
        support.clicked.connect(self.open_github_support)
        buttons.addWidget(support)
        buttons.addStretch()
        close = QtWidgets.QPushButton(self.translated('Stäng'))
        close.clicked.connect(dialog.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        copyright_label = QtWidgets.QLabel(APP_COPYRIGHT)
        copyright_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        copyright_label.setStyleSheet('color:#8994a6; font-size:10px')
        layout.addWidget(copyright_label)
        dialog.exec()

    def copy_diagnostics(self, parent=None):
        QtWidgets.QApplication.clipboard().setText(self.diagnostic_summary())
        QtWidgets.QMessageBox.information(parent or self, self.translated('Hjälp och support'), self.translated('Diagnostik kopierad till urklipp.'))

    def open_github_support(self):
        url = QtCore.QUrl('https://github.com/Tokke2/MediaConverterPro/issues/new')
        if not QtGui.QDesktopServices.openUrl(url):
            self.show_message('warning', 'Hjälp och support', 'GitHub-sidan kunde inte öppnas.')

    def open_error_log(self):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            ERROR_LOG_FILE.touch(exist_ok=True)
            if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(ERROR_LOG_FILE))):
                self.show_message('warning', 'Loggfel', 'Felloggen kunde inte öppnas:')
        except OSError as exc:
            LOGGER.exception('Could not open the error log')
            self.show_message('warning', 'Loggfel', f'Felloggen kunde inte öppnas: {exc}')

    def export_log(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, self.translated('Spara logg'), str(LOG_DIR / 'MediaForge-log.txt'), 'Text (*.txt)')
        if path:
            path = self.require_app_output(path)
            if path is None:
                return
            try:
                for h in LOGGER.handlers:
                    h.flush()
                log_files = sorted(LOG_ARCHIVE_DIR.glob('mediaforge-*.log')) + [LOG_FILE]
                parts = [log_file.read_text(encoding='utf-8') for log_file in log_files if log_file.exists()]
                content = '\n'.join(parts) if parts else self.activity_log.toPlainText()
                Path(path).write_text(content, encoding='utf-8')
                LOGGER.info('Logg exporterad: %s', path)
            except Exception as exc:
                LOGGER.exception('Loggexport misslyckades')
                self.show_message('warning', 'Loggfel', str(exc))

    def update_processing_output_mode(self, *_):
        mode = self.output_mode.currentData()
        in_source = mode in {'same_folder', 'overwrite'}
        self.archive.setEnabled(not in_source)
        self.archive_browse_button.setEnabled(not in_source)
        self.structure.setEnabled(not in_source)
        self.enhance_box.setEnabled(not in_source)
        if mode == 'same_folder':
            title = 'Mappjobb — rensade kopior i källmappen'
            self.overwrite.setText(self.translated('Ersätt tidigare _rensad-kopior'))
            hint = 'Alla stödda bild- och videofiler i källmappen bearbetas. Rensade kopior sparas bredvid källfilerna med suffixet _rensad.'
        elif mode == 'overwrite':
            title = 'Mappjobb — skriv över originalen'
            self.overwrite.setText(self.translated('Originalfiler skrivs över'))
            hint = 'Alla stödda bild- och videofiler i källmappen bearbetas. Original ersätts först när en tillfällig kopia har rensats klart.'
        else:
            title = 'Mappjobb — kopior i arkivmappen'
            self.overwrite.setText(self.translated('Skriv över arkivfiler'))
            hint = 'Alla stödda bild- och videofiler i källmappen bearbetas. Originalen lämnas orörda; kopior sparas i arkivmappen.'
        self.overwrite.setEnabled(mode != 'overwrite')
        self.files_group.setTitle(self.translated(title))
        self.folder_pipeline.setEnabled(mode == 'archive')
        if mode == 'archive' and self.folder_pipeline.currentData() == 'media_type':
            hint += '\n' + self.translated('Arbetsflöde: bearbeta och sortera resultaten i Bilder/Videor.')
        self.output_mode_hint.setText(self.translated(hint))
        self.enhance_box.setToolTip(self.translated('Bildförbättring används bara när resultatet sparas i arkivmappen.'))
        if hasattr(self, 'go'):
            button_text = 'Rensa metadata och skriv över alla filer…' if mode == 'overwrite' else 'Bearbeta alla filer i mappen'
            self.go.setText(self.translated(button_text))

    def collect_batch_plan(self):
        if not self.source.text():
            self.show_message('warning', 'Fel', 'Välj en giltig källmapp och arkivmapp.')
            return None
        root = Path(self.source.text()).expanduser().resolve()
        if not root.is_dir():
            self.show_message('warning', 'Fel', 'Välj en giltig källmapp och arkivmapp.')
            return None
        mode = self.output_mode.currentData()
        archive = None
        if mode == 'archive':
            archive = self.require_app_output(self.archive.text())
            if archive is None:
                return None
            if not self.archive.text():
                self.show_message('warning', 'Fel', 'Välj en giltig källmapp och arkivmapp.')
                return None
            if root == archive:
                self.show_message('warning', 'Fel', 'Arkivmappen måste skilja sig från källmappen.')
                return None
        elif not self.remove_all.isChecked():
            self.show_message('warning', 'Fel', 'Välj full metadatarensning innan du sparar i källmappen.')
            return None
        candidates = root.rglob('*') if self.recursive.isChecked() else root.iterdir()
        items = []
        skipped_symlinks = 0
        for path in candidates:
            if not path.is_file() or path.suffix.lower() not in MEDIA or any(part.startswith('.') for part in path.relative_to(root).parts):
                continue
            if mode == 'archive' and archive in (path, *path.parents):
                continue
            if mode == 'same_folder' and path.stem.lower().endswith('_rensad'):
                continue
            if mode == 'overwrite' and path.is_symlink():
                skipped_symlinks += 1
                continue
            items.append(path)
        items.sort()
        if not items:
            self.show_message('information', 'Inga filer', 'Inga bilder eller videor hittades.')
            return None
        output_location = archive if mode == 'archive' else root
        return root, archive, mode, output_location, items, skipped_symlinks

    @staticmethod
    def format_estimate_size(byte_count):
        value = float(max(0, byte_count))
        for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
            if value < 1024 or unit == 'TB':
                return f'{value:.1f} {unit}' if unit != 'B' else f'{int(value)} B'
            value /= 1024

    @staticmethod
    def format_estimate_duration(seconds):
        seconds = max(0, int(round(seconds)))
        if seconds < 60:
            return f'{seconds} s'
        if seconds < 3600:
            minutes, remainder = divmod(seconds, 60)
            return f'{minutes} min {remainder} s'
        hours, remainder = divmod(seconds, 3600)
        minutes = remainder // 60
        return f'{hours} h {minutes} min'

    def update_batch_estimate(self, items, output_location, mode):
        sizes = []
        for path in items:
            try:
                sizes.append(max(0, path.stat().st_size))
            except OSError:
                sizes.append(0)
        total_bytes = sum(sizes)
        required_bytes = max(sizes, default=0) if mode == 'overwrite' else total_bytes
        destination = Path(output_location)
        while not destination.exists() and destination != destination.parent:
            destination = destination.parent
        try:
            free_bytes = shutil.disk_usage(destination).free
        except OSError:
            free_bytes = None
        cumulative = [0]
        for size in sizes:
            cumulative.append(cumulative[-1] + size)
        self.batch_estimate_stats = {
            'count': len(items),
            'input_bytes': total_bytes,
            'required_bytes': required_bytes,
            'free_bytes': free_bytes,
            'cumulative_bytes': cumulative,
            'mode': mode,
        }
        self.batch_eta_seconds = None
        self.batch_eta_status = 'Tidsprognos visas efter första filen'
        self.render_batch_estimate()

    def render_batch_estimate(self):
        if not hasattr(self, 'batch_estimate_label'):
            return
        if not self.batch_estimate_stats:
            self.batch_estimate_label.setText(self.translated('Välj källmapp och beräkna förhandsuppskattning av filer, diskutrymme och återstående tid.'))
            self.batch_estimate_label.setAccessibleName(self.batch_estimate_label.text())
            return
        stats = self.batch_estimate_stats
        if self.batch_eta_status:
            eta = self.translated(self.batch_eta_status)
        elif self.batch_eta_seconds is not None:
            eta = self.translated('Beräknad återstående tid: {duration}').format(
                duration=self.format_estimate_duration(self.batch_eta_seconds),
            )
        else:
            eta = self.translated('Tidsprognos visas efter första filen')
        free = self.translated('Okänt') if stats['free_bytes'] is None else self.format_estimate_size(stats['free_bytes'])
        text = self.translated('Filer: {count} · Indata: {input_size} · Beräknat utrymme: ca {required_size} · Ledigt på målenheten: {free_space} · {eta}').format(
            count=stats['count'],
            input_size=self.format_estimate_size(stats['input_bytes']),
            required_size=self.format_estimate_size(stats['required_bytes']),
            free_space=free,
            eta=eta,
        )
        if stats['free_bytes'] is not None and stats['required_bytes'] > stats['free_bytes']:
            text += ' · ' + self.translated('Varning: uppskattat utrymme överstiger ledigt utrymme')
        self.batch_estimate_label.setText(text)
        self.batch_estimate_label.setAccessibleName(text)

    def invalidate_batch_estimate(self, *_):
        if self.worker and self.worker.isRunning():
            return
        self.batch_estimate_stats = None
        self.batch_eta_seconds = None
        self.batch_eta_status = 'Välj källmapp och beräkna förhandsuppskattning av filer, diskutrymme och återstående tid.'
        self.render_batch_estimate()

    def estimate_batch(self):
        plan = self.collect_batch_plan()
        if plan is None:
            return
        root, archive, mode, output_location, items, skipped_symlinks = plan
        self.update_batch_estimate(items, output_location, mode)
        LOGGER.info('Uppskattning skapad: %d filer från %s (%d symboliska länkar överhoppade)', len(items), root, skipped_symlinks)

    def update_batch_progress(self, done, total):
        self.progress.setMaximum(total)
        self.progress.setValue(done)
        stats = self.batch_estimate_stats
        if not stats or done <= 0 or total <= done:
            if stats and done >= total:
                self.batch_eta_status = 'Jobbet är klart'
                self.batch_eta_seconds = None
                self.render_batch_estimate()
            return
        elapsed = max(0.001, time.monotonic() - self.batch_started_at)
        done = min(done, len(stats['cumulative_bytes']) - 1)
        processed_bytes = stats['cumulative_bytes'][done]
        remaining_bytes = max(0, stats['input_bytes'] - processed_bytes)
        remaining_items = max(0, total - done)
        eta_by_items = elapsed / done * remaining_items
        if processed_bytes > 0:
            eta_by_bytes = elapsed / processed_bytes * remaining_bytes
            self.batch_eta_seconds = max(eta_by_items, eta_by_bytes)
        else:
            self.batch_eta_seconds = eta_by_items
        self.batch_eta_status = None
        self.render_batch_estimate()

    def start(self, only_files=None):
        if self.worker and self.worker.isRunning():
            return
        plan = self.collect_batch_plan()
        if plan is None:
            return
        root, archive, mode, output_location, items, skipped_symlinks = plan
        if only_files is not None:
            selected = {Path(path).expanduser().resolve() for path in only_files}
            items = [path for path in items if path.resolve() in selected]
            if not items:
                self.show_message('information', 'Inga nya filer', 'Inga av de nya filerna kan bearbetas med de valda inställningarna.')
                return
        if skipped_symlinks:
            LOGGER.warning('Överskrivning hoppade över %d symboliska länkar', skipped_symlinks)
        self.update_batch_estimate(items, output_location, mode)
        if mode == 'overwrite':
            answer = QtWidgets.QMessageBox.warning(
                self, self.translated('Bekräfta överskrivning'),
                self.translated('Skriv över originalfilerna? Detta kan inte ångras. MediaForge skapar en tillfällig kopia och ersätter varje original först när rensningen lyckats.'),
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        days, hours, minutes, seconds = [spin.value() for spin in self.offset_spins]
        delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        if self.sign.currentIndex():
            delta = -delta
        output_location = archive if mode == 'archive' else root
        settings = dict(root=root, archive=output_location, output_mode=mode, folder_pipeline=self.folder_pipeline.currentData(), structure=self.structure.isChecked(), overwrite=self.overwrite.isChecked(), enhance=self.enhance_box.isChecked() and mode == 'archive', factor=self.factor.currentIndex()+1, sharp=self.sliders['Skärpa'].value(), color=self.sliders['Färgstyrka'].value(), clarity=self.sliders['Klarhet/kontrast'].value(), keep_exif=self.keep_exif.isChecked(), watermark=self.watermark_box.isChecked(), watermark_text=self.watermark_text.text(), watermark_position=self.watermark_position.currentIndex(), watermark_opacity=self.watermark_opacity.value(), offset=self.offset.isChecked(), delta=delta, date=self.date_edit.dateTime().toPyDateTime(), metadata=self.meta.isChecked(), filesystem=self.fs.isChecked(), strip=self.strip.isChecked(), remove_all=self.remove_all.isChecked())
        self.worker = Worker(items, settings)
        self.worker.message.connect(self.append_batch_message)
        self.worker.message.connect(self.record)
        self.worker.progress.connect(self.update_batch_progress)
        self.worker.completed.connect(self.finished)
        self.go.setEnabled(False)
        self.stop.setEnabled(True)
        self.progress.setFormat(self.translated('Bearbetar %p% (%v/%m)'))
        self.progress.setMaximum(len(items))
        self.progress.setValue(0)
        self.progress.show()
        self.estimate_button.setEnabled(False)
        self.batch_started_at = time.monotonic()
        destination_text = str(output_location) if mode != 'overwrite' else f'originalfiler i {root}'
        self.append_main_log(f'Bearbetar {len(items)} filer → {destination_text}')
        LOGGER.info('Mappbearbetning startad: %d filer från %s (resultatläge %s)', len(items), root, mode)
        self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.cancelled = True
            LOGGER.info('Mappbearbetning: avbrott begärt')
            self.stop.setEnabled(False)

    def finished(self):
        self.go.setEnabled(True)
        self.stop.setEnabled(False)
        total = self.progress.maximum()
        done = min(self.progress.value(), total)
        cancelled = bool(self.worker and self.worker.cancelled and done < total)
        self.estimate_button.setEnabled(True)
        self.batch_eta_status = 'Jobbet avbröts' if cancelled else 'Jobbet är klart'
        self.batch_eta_seconds = None
        self.render_batch_estimate()
        if cancelled:
            self.progress.setFormat(self.translated('Avbrutet · %p% (%v/%m)'))
            message = self.translated('Mappbearbetningen avbröts efter {done} av {total} filer. Kontrollera loggen.').format(done=done, total=total)
            title = 'Bearbetning avbruten'
        else:
            self.progress.setValue(total)
            self.progress.setFormat(self.translated('Klart · %p% (%v/%m)'))
            message = self.translated('Mappbearbetningen är klar för {total} filer. Kontrollera loggen för eventuella FEL, DELVIS eller HOPPADES ÖVER.').format(total=total)
            title = 'Bearbetning klar'
        self.append_main_log(message)
        LOGGER.info('Mappbearbetning avslutad: %d/%d filer%s', done, total, ' (avbruten)' if cancelled else '')
        self.show_message('information', title, message)

    def restore_preferences(self):
        checkbox_keys = {
            'enhanceImages': 'enhance_box', 'keepExifOnExport': 'keep_exif',
            'writeMetadataDates': 'meta', 'writeFileDates': 'fs', 'stripSoftwareMetadata': 'strip',
            'removeAllMetadata': 'remove_all', 'recursiveFolders': 'recursive',
            'preserveFolderStructure': 'structure', 'overwriteArchive': 'overwrite',
            'imageRecursive': 'image_recursive', 'imageStripMetadata': 'image_strip', 'libraryRecursive': 'library_recursive', 'libraryKeepExif': 'library_keep_exif',
            'videoRecursive': 'video_recursive', 'audioRecursive': 'audio_recursive', 'duplicateRecursive': 'duplicate_recursive', 'colorRecursive': 'color_recursive', 'stabilizeRecursive': 'stabilize_recursive', 'cleanupRecursive': 'cleanup_recursive', 'codecRecursive': 'codec_recursive', 'musicRecursive': 'music_recursive',
            'conversionKeepMetadata': 'conversion_metadata',
        }
        for key, attribute in checkbox_keys.items():
            widget = getattr(self, attribute, None)
            if widget is not None:
                value = self.ui_settings.value(key, widget.isChecked(), type=bool)
                widget.setChecked(value)
        slider_keys = {'sharpness': 'Skärpa', 'colorStrength': 'Färgstyrka', 'clarity': 'Klarhet/kontrast'}
        for key, label in slider_keys.items():
            if label in self.sliders:
                self.sliders[label].setValue(int(self.ui_settings.value(key, self.sliders[label].value())))
        for key, attribute in {'scaleFactor': 'factor', 'videoSizeLimit': 'video_size', 'audioFormat': 'audio_format', 'processingOutputMode': 'output_mode', 'folderPipeline': 'folder_pipeline', 'colorSourceProfile': 'color_source_profile', 'colorTargetProfile': 'color_target_profile', 'stabilizeStrength': 'stabilize_strength', 'webQuality': 'web_quality', 'adQuality': 'ad_quality', 'jpegQuality': 'jpeg_quality', 'videoCrf': 'video_crf'}.items():
            widget = getattr(self, attribute, None)
            if widget is not None:
                value = int(self.ui_settings.value(key, widget.currentIndex() if isinstance(widget, QtWidgets.QComboBox) else widget.value()))
                if isinstance(widget, QtWidgets.QComboBox):
                    widget.setCurrentIndex(max(0, min(value, widget.count() - 1)))
                else:
                    widget.setValue(value)
        date_mode = self.ui_settings.value('dateMode', 'absolute')
        self.absolute.setChecked(date_mode != 'offset')
        self.offset.setChecked(date_mode == 'offset')
        self.sign.setCurrentIndex(int(self.ui_settings.value('dateOffsetSign', self.sign.currentIndex())))
        values = self.ui_settings.value('dateOffsetParts', [spin.value() for spin in self.offset_spins])
        try:
            for spin, value in zip(self.offset_spins, values):
                spin.setValue(int(value))
        except (TypeError, ValueError):
            pass

    def save_preferences(self):
        # QMainWindow.saveGeometry() includes the native window state. Do not
        # persist a minimized/maximized startup state: the app deliberately
        # starts minimized at each launch and should restore a normal-size frame.
        if self.isVisible() and not self.isMinimized():
            self.ui_settings.setValue('windowGeometry', self.saveGeometry())
        self.ui_settings.setValue('uiFontSize', self.ui_font_size)
        self.ui_settings.setValue('hiddenTabs', sorted(self.hidden_tabs))
        self.ui_settings.setValue('tabVisibilityConfigured', True)
        self.persist_tab_order()
        fields = {
            'sourceFolder': 'source', 'archiveFolder': 'archive',
            'imageSourceFolder': 'image_source', 'imageOutputFolder': 'image_destination', 'libraryFolder': 'library_source',
            'videoSourceFolder': 'video_source', 'videoOutputFolder': 'video_destination',
            'audioSourceFolder': 'audio_source', 'audioOutputFolder': 'audio_destination',
            'duplicateSourceFolder': 'duplicate_source',
            'colorSourceFolder': 'color_source', 'colorOutputFolder': 'color_destination',
            'stabilizeSourceFolder': 'stabilize_source', 'stabilizeOutputFolder': 'stabilize_destination',
            'cleanupSourceFolder': 'cleanup_source', 'cleanupOutputFolder': 'cleanup_destination',
            'codecSourceFolder': 'codec_source',
            'musicSourceFolder': 'music_source', 'musicOutputFolder': 'music_destination',
            'webOutputFolder': 'web_destination', 'adOutputFolder': 'ad_destination',
            'conversionOutputFolder': 'conversion_destination',
            'slideshowOutput': 'slideshow_output', 'slideshowMusic': 'slideshow_music',
        }
        for key, attribute in fields.items():
            field = getattr(self, attribute, None)
            if field is not None:
                if key in {'sourceFolder', 'imageSourceFolder', 'libraryFolder', 'videoSourceFolder', 'audioSourceFolder', 'duplicateSourceFolder', 'colorSourceFolder', 'stabilizeSourceFolder', 'cleanupSourceFolder', 'codecSourceFolder', 'musicSourceFolder', 'slideshowMusic'} or is_app_owned_path(field.text()):
                    self.ui_settings.setValue(key, field.text())
        current = self.tabs.currentWidget()
        if current is not None:
            current_index = self.tabs.indexOf(current)
            self.ui_settings.setValue('lastTab', current_index)
            self.ui_settings.setValue('lastTabId', current.property('tabVisibilityKey'))
        checkbox_keys = {
            'enhanceImages': 'enhance_box', 'keepExifOnExport': 'keep_exif',
            'writeMetadataDates': 'meta', 'writeFileDates': 'fs', 'stripSoftwareMetadata': 'strip',
            'removeAllMetadata': 'remove_all', 'recursiveFolders': 'recursive',
            'preserveFolderStructure': 'structure', 'overwriteArchive': 'overwrite',
            'imageRecursive': 'image_recursive', 'imageStripMetadata': 'image_strip', 'libraryRecursive': 'library_recursive', 'libraryKeepExif': 'library_keep_exif',
            'videoRecursive': 'video_recursive', 'audioRecursive': 'audio_recursive', 'duplicateRecursive': 'duplicate_recursive', 'colorRecursive': 'color_recursive', 'stabilizeRecursive': 'stabilize_recursive', 'cleanupRecursive': 'cleanup_recursive', 'codecRecursive': 'codec_recursive', 'musicRecursive': 'music_recursive',
            'conversionKeepMetadata': 'conversion_metadata', 'autoUpdateCheck': 'auto_update_action',
        }
        for key, attribute in checkbox_keys.items():
            widget = getattr(self, attribute, None)
            if widget is not None:
                self.ui_settings.setValue(key, widget.isChecked())
        for key, label in {'sharpness': 'Skärpa', 'colorStrength': 'Färgstyrka', 'clarity': 'Klarhet/kontrast'}.items():
            self.ui_settings.setValue(key, self.sliders[label].value())
        for key, attribute in {'scaleFactor': 'factor', 'videoSizeLimit': 'video_size', 'audioFormat': 'audio_format', 'processingOutputMode': 'output_mode', 'folderPipeline': 'folder_pipeline', 'colorSourceProfile': 'color_source_profile', 'colorTargetProfile': 'color_target_profile', 'stabilizeStrength': 'stabilize_strength', 'webQuality': 'web_quality', 'adQuality': 'ad_quality', 'jpegQuality': 'jpeg_quality', 'videoCrf': 'video_crf'}.items():
            widget = getattr(self, attribute, None)
            if widget is not None:
                self.ui_settings.setValue(key, widget.currentIndex() if isinstance(widget, QtWidgets.QComboBox) else widget.value())
        self.ui_settings.setValue('duplicateThreshold', self.duplicate_threshold.value())
        self.ui_settings.setValue('dateMode', 'offset' if self.offset.isChecked() else 'absolute')
        self.ui_settings.setValue('dateOffsetSign', self.sign.currentIndex())
        self.ui_settings.setValue('dateOffsetParts', [spin.value() for spin in self.offset_spins])
        if hasattr(self, 'slideshow_duration'):
            self.ui_settings.setValue('slideshowImages', [self.slideshow_image_list.item(index).data(QtCore.Qt.ItemDataRole.UserRole) for index in range(self.slideshow_image_list.count())])
            self.ui_settings.setValue('slideshowDuration', self.slideshow_duration.value())
            self.ui_settings.setValue('slideshowTransition', self.slideshow_transition.currentIndex())
            self.ui_settings.setValue('slideshowTransitionDuration', self.slideshow_transition_duration.value())
            self.ui_settings.setValue('slideshowSize', self.slideshow_size.currentIndex())
        self.ui_settings.sync()

    def closeEvent(self, event):
        if (not getattr(self, '_force_close', False)
                and getattr(self, 'tray_icon', None)
                and self.ui_settings.value('minimizeToTray', False, type=bool)):
            event.ignore()
            self.hide_to_system_tray()
            return
        git_worker = getattr(self, 'git_update_worker', None)
        if git_worker and git_worker.isRunning():
            if getattr(git_worker, 'apply_update', False) and not getattr(self, '_git_update_restart_pending', False):
                event.ignore()
                LOGGER.info('Stänger inte appen medan en GitHub-uppdatering skrivs till arbetskopian')
                return
            if not getattr(git_worker, 'apply_update', False):
                git_worker.cancel()
                if not git_worker.wait(5000):
                    event.ignore()
                    return
        if hasattr(self, 'auto_update_timer'):
            self.auto_update_timer.stop()
        if self.worker and self.worker.isRunning():
            self.cancel()
            self.worker.wait()
        if self.conversion_worker and self.conversion_worker.isRunning():
            self.cancel_conversion()
            self.conversion_worker.wait()
        if self.ad_worker and self.ad_worker.isRunning():
            self.cancel_ad_download()
            self.ad_worker.wait()
        if self.web_worker and self.web_worker.isRunning():
            self.cancel_web_download()
            self.web_worker.wait()
        if getattr(self, 'pip_worker', None) and self.pip_worker.isRunning():
            self.pip_worker.wait()
        if getattr(self, 'library_scan_worker', None) and self.library_scan_worker.isRunning():
            self.library_scan_worker.cancelled = True
            self.library_scan_worker.wait()
        for worker_name, cancel_method in (('image_worker', self.cancel_image_optimization), ('video_worker', self.cancel_video_conversion), ('audio_worker', self.cancel_video_audio), ('color_worker', self.cancel_color_conversion), ('stabilize_worker', self.cancel_video_stabilization), ('cleanup_worker', self.cancel_audio_cleanup), ('codec_worker', self.cancel_codec_report), ('duplicate_scan_worker', self.cancel_duplicate_scan), ('duplicate_move_worker', self.cancel_duplicate_move), ('music_worker', self.cancel_music_dvd), ('slideshow_worker', self.cancel_slideshow)):
            worker = getattr(self, worker_name, None)
            if worker and worker.isRunning():
                cancel_method()
                worker.wait()
        if hasattr(self, 'folder_watch_poll'):
            self.folder_watch_poll.stop()
            self.folder_watch_debounce.stop()
            watched = self.folder_watch.directories()
            if watched:
                self.folder_watch.removePaths(watched)
        if hasattr(self, 'keep_awake_timer'):
            self.keep_awake_timer.stop()
        self.set_system_awake(False)
        self.save_preferences()
        LOGGER.info('Applikationen stängs')
        LOGGER.removeHandler(self.qt_log_handler)
        event.accept()


class SingleInstanceGuard:
    """Own a per-user app lock and forward repeat launches to the active window."""

    def __init__(self):
        user = os.environ.get('USER') or os.environ.get('USERNAME') or str(os.getuid() if hasattr(os, 'getuid') else 'default')
        user_key = hashlib.sha256(user.casefold().encode('utf-8')).hexdigest()[:16]
        self.server_name = f'MediaForge-{user_key}'
        lock_path = Path(tempfile.gettempdir()) / f'{self.server_name}.lock'
        self.lock = QtCore.QLockFile(str(lock_path))
        self.lock.setStaleLockTime(0)
        self.server = None
        self.window = None
        self.owns_lock = False

    def acquire(self, request=b'1'):
        if not self.lock.tryLock(0):
            if self.activate_existing(request):
                return False
            # A primary process may hold the lock while it is still initializing.
            # Never start a second GUI just because its local socket is not ready yet.
            language = QtCore.QSettings(str(SETTINGS_FILE), QtCore.QSettings.Format.IniFormat).value('language', 'sv')
            message = (
                'MediaForge is already running, but its window could not be activated. Try again in a moment.'
                if language == 'en' else
                'MediaForge körs redan, men fönstret kunde inte aktiveras. Försök igen om en stund.'
            )
            QtWidgets.QMessageBox.warning(None, 'MediaForge', message)
            return False

        self.owns_lock = True
        QtNetwork.QLocalServer.removeServer(self.server_name)
        self.server = QtNetwork.QLocalServer()
        try:
            self.server.setSocketOptions(QtNetwork.QLocalServer.SocketOption.UserAccessOption)
        except (AttributeError, TypeError, RuntimeError):
            pass
        if not self.server.listen(self.server_name):
            error = self.server.errorString()
            self.server.close()
            QtNetwork.QLocalServer.removeServer(self.server_name)
            self.lock.unlock()
            self.owns_lock = False
            raise RuntimeError(f'Could not create the MediaForge single-instance server: {error}')
        self.server.newConnection.connect(self._accept_connections)
        return True

    def activate_existing(self, request=b'1'):
        for _ in range(20):
            socket = QtNetwork.QLocalSocket()
            socket.connectToServer(self.server_name)
            if socket.waitForConnected(150):
                socket.write(request or b'1')
                socket.waitForBytesWritten(500)
                socket.disconnectFromServer()
                return True
            socket.abort()
            time.sleep(0.1)
        return False

    def set_window(self, window):
        self.window = window

    def _accept_connections(self):
        while self.server and self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            socket.readyRead.connect(lambda current=socket: self._read_request(current))
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable():
                self._read_request(socket)

    def _read_request(self, socket):
        request = bytes(socket.readAll())
        if not request or self.window is None:
            return
        path = None
        try:
            payload = json.loads(request.decode('utf-8'))
            candidate = payload.get('path') if isinstance(payload, dict) else None
            if candidate:
                path = str(Path(candidate).expanduser())
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            pass
        if path:
            QtCore.QTimer.singleShot(0, lambda current=path: self.window.open_external_path(current, activate=True))
        else:
            QtCore.QTimer.singleShot(0, self.window.show_from_system_tray)

    def release(self):
        if self.server is not None:
            self.server.close()
            self.server = None
            QtNetwork.QLocalServer.removeServer(self.server_name)
        if self.owns_lock:
            self.lock.unlock()
            self.owns_lock = False


if __name__ == '__main__':
    def log_uncaught(exc_type, exc_value, exc_tb):
        LOGGER.critical('Ohanterat fel', exc_info=(exc_type, exc_value, exc_tb))
        QtWidgets.QMessageBox.critical(None, 'MediaForge - error', f'{exc_value}\n\nError log: {ERROR_LOG_FILE}\nFull log: {LOG_FILE}')
    sys.excepthook = log_uncaught
    if sys.platform == 'win32':
        try:
            # Keep taskbar grouping and window identity on MediaForge, not pythonw.exe.
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Tokke2.MediaForge')
        except (AttributeError, OSError) as exc:
            LOGGER.warning('Kunde inte ange MediaForge-appens aktivitetsfälts-ID: %s', exc)
    app = QtWidgets.QApplication(sys.argv)
    app.setWindowIcon(brand_icon())
    requested_path = None
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        candidate = Path(sys.argv[1]).expanduser()
        if candidate.exists() and (candidate.is_dir() or candidate.suffix.lower() in ImageLibraryScanWorker.IMAGE_EXTENSIONS):
            requested_path = candidate.resolve()
    request_payload = json.dumps({'path': str(requested_path)}).encode('utf-8') if requested_path else b'1'
    single_instance = SingleInstanceGuard()
    try:
        if not single_instance.acquire(request_payload):
            sys.exit(0)
    except RuntimeError as exc:
        LOGGER.critical('Could not establish single-instance guard: %s', exc)
        QtWidgets.QMessageBox.critical(None, 'MediaForge', str(exc))
        sys.exit(1)
    window = Window()
    single_instance.set_window(window)
    app.aboutToQuit.connect(single_instance.release)
    if requested_path is not None:
        window.open_external_path(requested_path, activate=False)
    # Discard a saved Normal/Maximized flag before starting. restoreGeometry()
    # may restore that native state, and OR-ing WindowMinimized leaves both
    # flags set on some window managers (which can show the window normally).
    # Always start with a clean state so login launch behaves like a manual
    # launch. The window starts hidden in the tray when a tray icon already
    # exists, otherwise minimized to the taskbar; start_tray_retry() then
    # moves it to the tray as soon as a visible tray icon exists. This also
    # covers login launches where Explorer/the tray is not ready yet.
    window.setWindowState(QtCore.Qt.WindowState.WindowNoState)
    if getattr(window, 'tray_icon', None) is not None:
        window.hide()
    else:
        window.showMinimized()
    window.start_tray_retry()
    LOGGER.info('Startup window minimized; waiting for system tray')
    sys.exit(app.exec())
