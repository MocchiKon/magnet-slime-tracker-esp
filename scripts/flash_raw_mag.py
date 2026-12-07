"""Back up an ESP tracker's flash, then write only the firmware application image.

Used to put this fork's firmware (raw magnetometer streaming) on a SlimeVR WiFi
tracker without losing what the tracker has stored:

  1. check the firmware file: a PlatformIO firmware.bin application image for
     ESP8266 or one ESP32 chip (merged/factory images are refused);
  2. connect to the tracker (one esptool session for everything below, so the
     tracker stays in its bootloader and its firmware never runs in between);
  3. read the whole flash twice and compare the SHA-256 of both reads; stop if
     they differ. The backup and a .json description are kept;
  4. write the application image only:
     - ESP8266: at 0x0 (the image holds the eboot bootloader and the
       application, as PlatformIO's upload does). The LittleFS (IMU calibration)
       and the SDK area at the end of the flash (WiFi credentials) are not
       touched; the script checks the image ends before the LittleFS it finds;
     - ESP32 family: into the first application partition of the partition table
       read from the backup (factory, else ota_0: 0x10000 with Arduino's default
       table), then otadata is rewritten so that the bootloader starts that
       partition: the bytes of Arduino's boot_app0.bin (select ota_0), as
       PlatformIO's upload writes them, or blank for a factory partition. NVS
       (WiFi credentials) and the LittleFS partition (IMU calibration) are not
       touched;
  5. verify the written image (MD5 read back), read otadata back, reset the
     tracker and print how to restore the backup.

--restore writes a backup made by this script back to the whole flash.

--dry-run prints every esptool step as the equivalent esptool command and opens
no serial port. Run by hand, each of those commands connects (and resets the chip)
on its own.

Needs esptool 5 (pip install "esptool>=5,<6"); flash-raw-mag.ps1 sets up a venv.
"""

import argparse
import datetime
import hashlib
import json
import os
import struct
import sys
from pathlib import Path

ESPTOOL_REQUIREMENT = "esptool>=5,<6"
CONNECT_BAUD = 115200
DEFAULT_BAUD = 460800

# Image chip IDs of ESP32-family images (esp_image_header_t.chip_id)
ESP32_CHIP_IDS = {
    0: "ESP32",
    2: "ESP32-S2",
    5: "ESP32-C3",
    9: "ESP32-S3",
    12: "ESP32-C2",
    13: "ESP32-C6",
    16: "ESP32-H2",
}
IMAGE_MAGIC = 0xE9
APP_DESC_MAGIC = b"\x32\x54\xcd\xab"  # esp_app_desc_t.magic_word 0xABCD5432 (LE)

PARTITION_TABLE_OFFSET = 0x8000
PARTITION_TABLE_MAX_SIZE = 0xC00
PART_TYPE_APP, PART_TYPE_DATA = 0x00, 0x01
PART_APP_FACTORY, PART_APP_OTA_0 = 0x00, 0x10
PART_DATA_OTA, PART_DATA_NVS = 0x00, 0x02
PART_DATA_FS = (0x81, 0x82, 0x83)  # fat, spiffs, littlefs

# Arduino-ESP32's default.csv (4 MB), used by every ESP32 environment of this
# project. Only for --dry-run: a real run reads the table from the tracker.
ARDUINO_DEFAULT_PARTITIONS = [
    ("nvs", PART_TYPE_DATA, PART_DATA_NVS, 0x9000, 0x5000),
    ("otadata", PART_TYPE_DATA, PART_DATA_OTA, 0xE000, 0x2000),
    ("app0", PART_TYPE_APP, PART_APP_OTA_0, 0x10000, 0x140000),
    ("app1", PART_TYPE_APP, PART_APP_OTA_0 + 1, 0x150000, 0x140000),
    ("spiffs", PART_TYPE_DATA, 0x82, 0x290000, 0x160000),
    ("coredump", PART_TYPE_DATA, 0x03, 0x3F0000, 0x10000),
]

# ESP8266 Arduino flash layouts (tools/sdk/ld/eagle.flash.*.ld): filesystem start
# offsets. The sketch area always starts at 0x0 and is at most 1 MB.
ESP8266_FS_STARTS = sorted({
    0x5B000, 0x6B000, 0x73000, 0x7B000, 0xBB000, 0xCB000, 0xD3000, 0xD7000,
    0xDB000, 0xEB000, 0xFB000, 0x100000, 0x180000, 0x1C0000, 0x1E0000,
    0x1F0000, 0x1FB000, 0x200000, 0x300000, 0x3FB000,
})
ESP8266_MAX_SKETCH_END = 0x100000
LITTLEFS_MAGIC = b"littlefs"


def boot_app0():
    """Arduino-ESP32's tools/partitions/boot_app0.bin (8 KiB), which PlatformIO's
    upload writes to otadata: entry 0 has ota_seq 1 (= start ota_0) and its CRC,
    entry 1 is invalid, everything else is 0xFF."""
    entry0 = struct.pack("<I20sII", 1, b"\xff" * 20, 0xFFFFFFFF, 0x4743989A)
    entry1 = struct.pack("<I", 0)
    return entry0.ljust(0x1000, b"\xff") + entry1.ljust(0x1000, b"\xff")


def otadata_contents(target, otadata):
    """(bytes, file name, description) to write to otadata so that the bootloader
    starts `target`."""
    if target.subtype == PART_APP_OTA_0 and otadata.size == 0x2000:
        return boot_app0(), "boot_app0.bin", f"Arduino's boot_app0.bin: start {target.label}, as PlatformIO's upload does"
    return b"\xff" * otadata.size, "otadata-blank.bin", f"blank: the bootloader starts {target.label}"


# USB devices that are certainly not an ESP tracker's USB-serial bridge
NOT_ESP_USB = [
    (0x1209, range(0x7690, 0x76A0), "SlimeVR nRF receiver/tracker"),
    (0x1915, range(0x0000, 0x10000), "Nordic nRF device"),
]
ESP_USB_BRIDGES = {
    (0x1A86, 0x7522): "CH340",
    (0x1A86, 0x7523): "CH340",
    (0x1A86, 0x5523): "CH341",
    (0x1A86, 0x55D3): "CH343",
    (0x1A86, 0x55D4): "CH9102",
    (0x10C4, 0xEA60): "CP210x",
    (0x0403, 0x6001): "FTDI FT232",
    (0x0403, 0x6015): "FTDI FT231X",
    (0x303A, 0x1001): "ESP32 native USB",
    (0x303A, 0x0002): "ESP32-S2/S3 native USB",
}


class Abort(Exception):
    """Stops the script before (or without) writing anything further."""


def log(msg=""):
    print(msg, flush=True)


def human(n):
    return f"{n} bytes ({n / 1024:.0f} KiB)" if n < 1024 * 1024 else f"{n} bytes ({n / 1048576:.2f} MiB)"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def esptool_cmd(port, baud, *args):
    """The esptool command line doing the same as one step of this script."""
    quoted = [f'"{a}"' if (" " in str(a)) else str(a) for a in args]
    return " ".join(["esptool", "--port", port, "--baud", str(baud), *quoted])


# --------------------------------------------------------------------------- images


class FirmwareImage:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_file():
            raise Abort(f"Firmware file not found: {self.path}")
        self.data = self.path.read_bytes()
        self.chip, self.details = classify_image(self.data)
        self.sha256 = sha256(self.data)


def classify_image(data):
    """Returns (chip name, description) of a PlatformIO firmware.bin, or aborts."""
    if len(data) < 0x1010 or data[0] != IMAGE_MAGIC:
        raise Abort("Not an ESP firmware image (no 0xE9 image header at offset 0).")
    if data[32:36] == APP_DESC_MAGIC:
        chip_id = struct.unpack_from("<H", data, 12)[0]
        chip = ESP32_CHIP_IDS.get(chip_id)
        if chip is None:
            raise Abort(f"ESP32-family application image for unknown chip id {chip_id}.")
        idf = data[144:176].split(b"\0")[0].decode("ascii", "replace")
        return chip, f"{chip} application image (ESP-IDF {idf})"
    if data[0x1000] == IMAGE_MAGIC:
        return "ESP8266", "ESP8266 Arduino image (eboot bootloader + application)"
    raise Abort(
        "Not a PlatformIO application image (firmware.bin). Merged/factory images "
        "and other formats are refused: they would overwrite the bootloader, the "
        "partition table or the stored settings."
    )


# ------------------------------------------------------------------- flash layouts


class Partition:
    def __init__(self, label, ptype, subtype, offset, size):
        self.label, self.type, self.subtype = label, ptype, subtype
        self.offset, self.size = offset, size

    @property
    def end(self):
        return self.offset + self.size

    def __str__(self):
        return f"{self.label} 0x{self.offset:06x}-0x{self.end - 1:06x}"


def parse_partition_table(table):
    """Parses an ESP-IDF partition table (bytes from 0x8000), checking its MD5."""
    parts = []
    for pos in range(0, min(len(table), PARTITION_TABLE_MAX_SIZE), 32):
        entry = table[pos:pos + 32]
        if len(entry) < 32 or entry == b"\xff" * 32:
            break
        if entry[:2] == b"\xeb\xeb":
            if entry[16:32] != hashlib.md5(table[:pos]).digest():
                raise Abort("The partition table's MD5 does not match: table damaged.")
            continue
        if entry[:2] != b"\xaa\x50":
            raise Abort(f"Invalid partition table entry at 0x{PARTITION_TABLE_OFFSET + pos:x}.")
        _, ptype, subtype, offset, size, name, _ = struct.unpack("<2sBBLL16sL", entry)
        label = name.split(b"\0")[0].decode("ascii", "replace")
        parts.append(Partition(label, ptype, subtype, offset, size))
    if not parts:
        raise Abort("No partition table at 0x8000.")
    return parts


def plan_esp32(parts, image_size, flash_size):
    """Returns (target app partition, otadata partition or None, kept partitions)."""
    apps = [p for p in parts if p.type == PART_TYPE_APP]
    target = next((p for p in apps if p.subtype == PART_APP_FACTORY), None)
    if target is None:
        target = next((p for p in apps if p.subtype == PART_APP_OTA_0), None)
    if target is None:
        raise Abort("The partition table has no factory or ota_0 application partition.")
    if image_size > target.size:
        raise Abort(f"The image ({human(image_size)}) does not fit in {target} ({human(target.size)}).")
    if target.end > flash_size:
        raise Abort(f"{target} lies beyond the end of the flash.")
    otadata = next((p for p in parts if p.type == PART_TYPE_DATA and p.subtype == PART_DATA_OTA), None)
    kept = [p for p in parts if p.type == PART_TYPE_DATA and (p.subtype == PART_DATA_NVS or p.subtype in PART_DATA_FS)]
    for p in kept:
        if p.offset < target.offset + image_size and target.offset < p.end:
            raise Abort(f"The image would overlap {p}.")
    return target, otadata, kept


def find_littlefs_esp8266(flash):
    """Lowest known ESP8266 filesystem start holding a LittleFS superblock, or None."""
    for start in ESP8266_FS_STARTS:
        for block in (0x1000, 0x2000):
            for blk in (0, 1):
                pos = start + blk * block + 8
                if flash[pos:pos + 8] == LITTLEFS_MAGIC:
                    return start
    return None


def plan_esp8266(image_size, flash_size, flash):
    """Checks the image leaves the filesystem and SDK area alone; returns a note."""
    sketch_end = ESP8266_MAX_SKETCH_END if flash_size >= 0x200000 else 0xEB000
    fs_start = find_littlefs_esp8266(flash) if flash is not None else None
    if fs_start is not None:
        if image_size > fs_start:
            raise Abort(f"The image ({human(image_size)}) would overwrite the LittleFS at 0x{fs_start:06x}.")
        note = f"LittleFS (IMU calibration) found at 0x{fs_start:06x}: untouched"
    elif flash is not None:
        note = "no LittleFS found at the usual offsets (no stored calibration?)"
    else:
        note = "LittleFS location checked in the backup during a real run"
    if image_size > sketch_end:
        raise Abort(f"The image ({human(image_size)}) is larger than the sketch area (0x{sketch_end:x}).")
    return note


# ---------------------------------------------------------------------- the device


def choose_port(requested, dry_run):
    if requested:
        return requested
    try:
        from serial.tools import list_ports
    except ImportError:
        raise Abort("pyserial is missing (it comes with esptool). Pass --port.")
    ports = sorted(list_ports.comports(), key=lambda p: p.device)
    candidates = []
    log("Serial ports:")
    for p in ports:
        vid, pid = p.vid, p.pid
        note = ""
        blocked = False
        if vid is not None:
            for bvid, pids, name in NOT_ESP_USB:
                if vid == bvid and pid in pids:
                    note, blocked = f"{name}, not an ESP tracker: not selectable", True
            if not blocked:
                note = ESP_USB_BRIDGES.get((vid, pid), "")
                note = f"{note} (USB-serial bridge used by ESP boards)" if note else "unknown USB device"
            ids = f"{vid:04X}:{pid:04X}"
        else:
            ids, note, blocked = "----:----", "not a USB device: not selectable", True
        index = "" if blocked else f"[{len(candidates) + 1}]"
        if not blocked:
            candidates.append(p.device)
        log(f"  {index:>4} {p.device:<8} {ids}  {p.description}  - {note}")
    if dry_run:
        log("Dry run: no port chosen, using COMx in the commands below.")
        return "COMx"
    if not candidates:
        raise Abort("No selectable serial port. Plug in the tracker (switched on) and try again.")
    answer = input("Number of the tracker's port (Enter to cancel): ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(candidates):
        raise Abort("No port chosen.")
    return candidates[int(answer) - 1]


def confirm(question, assume_yes):
    if assume_yes:
        log(f"{question} yes (--yes)")
        return
    if input(f"{question} Type YES to continue: ").strip() != "YES":
        raise Abort("Cancelled, nothing was written.")


class Device:
    """One esptool session: chip detection, stub, baud rate, flash attached."""

    def __init__(self, port, baud):
        import esptool
        from esptool.cmds import attach_flash, detect_chip, detect_flash_size, run_stub
        from esptool.util import flash_size_bytes

        self.esptool_version = esptool.__version__
        if not self.esptool_version.startswith("5."):
            raise Abort(f"esptool {self.esptool_version} found, this script needs {ESPTOOL_REQUIREMENT}.")
        log(f"Connecting to {port} (esptool {self.esptool_version})...")
        self.rom = detect_chip(port, baud=CONNECT_BAUD, connect_mode="default-reset")
        try:
            self.esp = self.rom
            self.chip = self.esp.CHIP_NAME
            if self.esp.secure_download_mode:
                raise Abort("The chip is in Secure Download Mode: its flash cannot be read.")
            if self.chip != "ESP8266":
                if self.esp.get_flash_encryption_enabled():
                    raise Abort("Flash encryption is enabled on this chip: not supported.")
                if self.esp.get_secure_boot_enabled():
                    raise Abort("Secure boot is enabled on this chip: an unsigned image would not boot.")
            self.esp = run_stub(self.esp)
            if baud > CONNECT_BAUD:
                self.esp.change_baud(baud)
            attach_flash(self.esp)
            self.mac = ":".join(f"{b:02X}" for b in self.esp.read_mac("BASE_MAC"))
            size = detect_flash_size(self.esp)
            self.flash_size_name = size
            self.flash_size = flash_size_bytes(size) if size else None
        except BaseException:
            self.close()
            raise

    def read(self, offset, size, output=None):
        from esptool.cmds import read_flash
        return read_flash(self.esp, offset, size, str(output) if output else None)

    def write(self, offset, data):
        from esptool.cmds import write_flash
        write_flash(self.esp, [(offset, data)], flash_freq="keep", flash_mode="keep", flash_size="keep")

    def verify(self, offset, data):
        from esptool.cmds import verify_flash
        verify_flash(self.esp, [(offset, data)])

    def reset(self):
        from esptool.cmds import reset_chip
        reset_chip(self.esp, "hard-reset")

    def close(self):
        try:
            self.rom._port.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- steps


def size_from_name(name):
    name = name.upper().replace("IB", "B")
    if name.endswith("MB"):
        return int(name[:-2]) * 1024 * 1024
    if name.endswith("KB"):
        return int(name[:-2]) * 1024
    raise Abort(f"Unknown flash size '{name}' (use e.g. 4MB).")


def backup_paths(backup_dir, chip, mac):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"{chip}-{mac.replace(':', '')}-{stamp}"
    return backup_dir / f"{base}.bin", backup_dir / f"{base}.json"


def make_backup(dev, size, path, meta_path, port, baud, firmware):
    """Reads the whole flash twice, keeps the first read if both are identical."""
    path.parent.mkdir(parents=True, exist_ok=True)
    first = path.with_name(path.name + ".part")
    second = path.with_name(path.name + ".check")
    log(f"\n[backup 1/2] {esptool_cmd(port, baud, 'read-flash', '0x0', hex(size), first)}")
    dev.read(0, size, first)
    log(f"[backup 2/2] {esptool_cmd(port, baud, 'read-flash', '0x0', hex(size), second)}")
    dev.read(0, size, second)
    a, b = first.read_bytes(), second.read_bytes()
    if len(a) != size or len(b) != size:
        raise Abort(f"Backup failed: read {len(a)} and {len(b)} bytes, expected {size}. Nothing was written.")
    if sha256(a) != sha256(b):
        raise Abort(
            "Backup failed: the two reads of the flash differ (unreliable connection?). "
            f"Nothing was written. Both reads are kept: {first}, {second}. "
            "Try again, with a lower --baud (e.g. 115200)."
        )
    if a.count(a[0]) == len(a):
        raise Abort(f"Backup failed: the flash read back as 0x{a[0]:02x} everywhere. Nothing was written.")
    first.replace(path)
    second.unlink()
    meta = {
        "chip": dev.chip,
        "mac": dev.mac,
        "flash_size": size,
        "sha256": sha256(a),
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "esptool": dev.esptool_version,
        "firmware_written_after_backup": str(firmware.path) if firmware else None,
        "firmware_sha256": firmware.sha256 if firmware else None,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    log(f"Backup verified (both reads SHA-256 {meta['sha256']}):\n  {path}\n  {meta_path}")
    return a


def print_restore(path, port, baud, chip):
    log("\nTo restore the backup (the whole flash as it was, including WiFi and calibration):")
    log(f"  powershell -ExecutionPolicy Bypass -File scripts\\flash-raw-mag.ps1 -Restore \"{path}\" -Port {port}")
    log(f"  or by hand: {esptool_cmd(port, baud, 'write-flash', '0x0', path)}")
    log(f'  (esptool is installed in this Python: "{sys.executable}" -m esptool ...)')


def flash(args, firmware):
    log(f"Firmware: {firmware.path}\n  {firmware.details}, {human(len(firmware.data))}, SHA-256 {firmware.sha256}")
    port = choose_port(args.port, args.dry_run)
    baud = args.baud

    if args.dry_run:
        chip = args.chip or firmware.chip
        flash_size = size_from_name(args.flash_size or "4MB")
        log(f"\nDRY RUN: nothing is opened or written. Assumed: {chip}, {human(flash_size)} flash"
            f"{'' if args.flash_size else ' (--flash-size to change)'}.")
        if chip.upper() != firmware.chip.upper():
            raise Abort(f"The image is for {firmware.chip}, not {chip}: a real run would stop here.")
        log("A real run does all steps below in one esptool session.\n")
        log(f"[connect]  {esptool_cmd(port, baud, 'flash-id')}   (chip, MAC, flash size; stops on any other chip)")
        bpath, mpath = backup_paths(Path(args.backup_dir), chip, "<MAC>")
        log(f"[backup]   {esptool_cmd(port, baud, 'read-flash', '0x0', hex(flash_size), bpath)}")
        log(f"[check]    {esptool_cmd(port, baud, 'read-flash', '0x0', hex(flash_size), str(bpath) + '.check')}")
        log("           (SHA-256 of both reads must match, else stop)")
        backup = None
        if args.partition_table:
            blob = Path(args.partition_table).read_bytes()
            backup = blob if len(blob) > PARTITION_TABLE_OFFSET else b"\xff" * PARTITION_TABLE_OFFSET + blob
    else:
        dev = Device(port, baud)
        try:
            return flash_device(args, firmware, dev, port, baud)
        finally:
            dev.close()

    # Dry run: the write plan, from the assumed or given partition table
    if chip == "ESP8266":
        note = plan_esp8266(len(firmware.data), flash_size, None)
        log(f"[write]    {esptool_cmd(port, baud, 'write-flash', '--flash-mode', 'keep', '--flash-freq', 'keep', '--flash-size', 'keep', '0x0', firmware.path)}")
        log(f"[verify]   {esptool_cmd(port, baud, 'verify-flash', '0x0', firmware.path)}")
        log(f"           {note}; SDK area at the end of the flash (WiFi credentials): untouched")
    else:
        if backup is not None:
            parts = parse_partition_table(backup[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + PARTITION_TABLE_MAX_SIZE])
            source = f"partition table from {args.partition_table}"
        else:
            parts = [Partition(*p) for p in ARDUINO_DEFAULT_PARTITIONS]
            source = "Arduino default partition table (a real run reads the tracker's own)"
        target, otadata, kept = plan_esp32(parts, len(firmware.data), flash_size)
        log(f"           {source}: {', '.join(str(p) for p in parts)}")
        log(f"[write]    {esptool_cmd(port, baud, 'write-flash', '--flash-mode', 'keep', '--flash-freq', 'keep', '--flash-size', 'keep', hex(target.offset), firmware.path)}")
        log(f"[verify]   {esptool_cmd(port, baud, 'verify-flash', hex(target.offset), firmware.path)}")
        if otadata:
            _, name, what = otadata_contents(target, otadata)
            log(f"[otadata]  {esptool_cmd(port, baud, 'write-flash', hex(otadata.offset), name)}   ({what})")
            log(f"[check]    {esptool_cmd(port, baud, 'read-flash', hex(otadata.offset), hex(otadata.size), 'otadata.bin')}   (must equal {name})")
        log(f"           untouched: {', '.join(str(p) for p in kept) or 'no NVS/filesystem partition found'}")
    log("[reset]    hard reset through the RTS line (esptool's default --after hard-reset)")
    print_restore(bpath, port, baud, chip)
    return 0


def flash_device(args, firmware, dev, port, baud):
    log(f"Connected: {dev.chip}, MAC {dev.mac}, flash {dev.flash_size_name or 'unknown'}")
    flash_size = dev.flash_size
    if args.flash_size:
        given = size_from_name(args.flash_size)
        if flash_size is not None and flash_size != given:
            raise Abort(f"Detected flash size {human(flash_size)} differs from --flash-size {args.flash_size}.")
        flash_size = given
    if flash_size is None:
        raise Abort("Could not detect the flash size. Pass --flash-size (e.g. 4MB) if you know it.")

    if dev.chip.upper() != firmware.chip.upper():
        raise Abort(f"The image is for {firmware.chip} but the tracker is an {dev.chip}. Nothing was written.")

    bpath, mpath = backup_paths(Path(args.backup_dir), dev.chip, dev.mac)
    backup = make_backup(dev, flash_size, bpath, mpath, port, baud, firmware)

    if dev.chip == "ESP8266":
        offset, otadata = 0, None
        note = plan_esp8266(len(firmware.data), flash_size, backup)
        log(f"\nPlan: write {human(len(firmware.data))} at 0x0 (eboot + application).\n  {note}")
        log("  SDK area at the end of the flash (WiFi credentials): untouched")
    else:
        parts = parse_partition_table(backup[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + PARTITION_TABLE_MAX_SIZE])
        target, otadata, kept = plan_esp32(parts, len(firmware.data), flash_size)
        offset = target.offset
        log(f"\nPartition table: {', '.join(str(p) for p in parts)}")
        log(f"Plan: write {human(len(firmware.data))} into {target}")
        if otadata:
            log(f"  then rewrite {otadata} ({otadata_contents(target, otadata)[2]})")
        log(f"  untouched: {', '.join(str(p) for p in kept) or 'no NVS/filesystem partition found'}")

    confirm("Write the firmware now?", args.yes)

    try:
        log(f"\n[write]   {esptool_cmd(port, baud, 'write-flash', hex(offset), firmware.path)}")
        dev.write(offset, firmware.data)
        log(f"[verify]  {esptool_cmd(port, baud, 'verify-flash', hex(offset), firmware.path)}")
        dev.verify(offset, firmware.data)
        if otadata:
            contents, name, _ = otadata_contents(target, otadata)
            log(f"[otadata] {esptool_cmd(port, baud, 'write-flash', hex(otadata.offset), name)}")
            dev.write(otadata.offset, contents)
            if dev.read(otadata.offset, otadata.size) != contents:
                raise Abort(
                    "otadata reads back wrong: the tracker may still start the old firmware "
                    "from its other application partition."
                )
    except BaseException:
        log("\nWriting did not complete. The tracker may not start until it is flashed again.")
        print_restore(bpath, port, baud, dev.chip)
        raise
    log("Written and verified. Resetting the tracker...")
    dev.reset()
    log("\nDone. If the tracker does not restart by itself (boards without auto-reset, such as")
    log("the official SlimeVR boards), switch it off and on.")
    print_restore(bpath, port, baud, dev.chip)
    return 0


def restore(args):
    path = Path(args.restore)
    if not path.is_file():
        raise Abort(f"Backup not found: {path}")
    data = path.read_bytes()
    meta_path = path.with_suffix(".json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else None
    log(f"Backup: {path}, {human(len(data))}, SHA-256 {sha256(data)}")
    if meta:
        log(f"  made from {meta['chip']} {meta['mac']} on {meta['created']}")
        if meta["sha256"] != sha256(data):
            raise Abort("The backup's SHA-256 does not match its .json: the file changed. Nothing was written.")
    else:
        log("  no .json next to it: chip and MAC cannot be checked")
    port = choose_port(args.port, args.dry_run)
    baud = args.baud
    if args.dry_run:
        log("\nDRY RUN: nothing is opened or written.")
        log(f"[connect] {esptool_cmd(port, baud, 'flash-id')}   (chip, MAC and flash size must match the backup)")
        log(f"[write]   {esptool_cmd(port, baud, 'write-flash', '--flash-mode', 'keep', '--flash-freq', 'keep', '--flash-size', 'keep', '0x0', path)}")
        log(f"[verify]  {esptool_cmd(port, baud, 'verify-flash', '0x0', path)}")
        log("[reset]   hard reset through the RTS line (esptool's default --after hard-reset)")
        return 0
    dev = Device(port, baud)
    try:
        log(f"Connected: {dev.chip}, MAC {dev.mac}, flash {dev.flash_size_name or 'unknown'}")
        if meta and (meta["chip"] != dev.chip or meta["mac"] != dev.mac):
            raise Abort(f"This backup is from {meta['chip']} {meta['mac']}, not from this tracker. Nothing was written.")
        if dev.flash_size is not None and len(data) != dev.flash_size:
            raise Abort(f"The backup has {human(len(data))}, the flash {human(dev.flash_size)}. Nothing was written.")
        confirm("Overwrite the whole flash with the backup?", args.yes)
        log(f"[write]  {esptool_cmd(port, baud, 'write-flash', '0x0', path)}")
        dev.write(0, data)
        log(f"[verify] {esptool_cmd(port, baud, 'verify-flash', '0x0', path)}")
        dev.verify(0, data)
        log("Restored and verified. Resetting the tracker...")
        dev.reset()
        return 0
    finally:
        dev.close()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Back up an ESP tracker's flash, then write only the firmware application image.",
    )
    ap.add_argument("firmware", nargs="?", help="firmware .bin (PlatformIO .pio/build/<env>/firmware.bin or a CI artifact)")
    ap.add_argument("--restore", metavar="BACKUP", help="write a backup made by this script back to the whole flash")
    ap.add_argument("--port", help="serial port (e.g. COM5); without it the ports are listed and you choose")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD, help=f"baud rate for reading/writing (default {DEFAULT_BAUD})")
    ap.add_argument("--backup-dir", default=str(Path.home() / "SlimeVR-tracker-backups"),
                    help="where backups go (default: %(default)s)")
    ap.add_argument("--yes", action="store_true", help="do not ask before writing")
    ap.add_argument("--dry-run", action="store_true", help="print the esptool steps, open no serial port")
    ap.add_argument("--chip", help="dry run: chip to assume (default: the image's chip)")
    ap.add_argument("--flash-size", help="flash size if it cannot be detected (dry run: assumed, default 4MB)")
    ap.add_argument("--partition-table", metavar="FILE",
                    help="dry run (ESP32): plan from this backup or partitions.bin instead of Arduino's default table")
    args = ap.parse_args(argv)

    if bool(args.firmware) == bool(args.restore):
        ap.error("give either a firmware .bin or --restore BACKUP")
    if not args.dry_run and (args.chip or args.partition_table):
        ap.error("--chip and --partition-table are for --dry-run only")
    try:
        if args.restore:
            return restore(args)
        return flash(args, FirmwareImage(args.firmware))
    except Abort as e:
        log(f"\nSTOPPED: {e}")
        return 1
    except KeyboardInterrupt:
        log("\nInterrupted.")
        return 1
    except Exception as e:  # esptool's FatalError and serial errors
        log(f"\nERROR: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
