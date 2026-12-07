# SlimeVR Tracker firmware for ESP: raw magnetometer fork

A fork of [SlimeVR-Tracker-ESP](https://github.com/SlimeVR/SlimeVR-Tracker-ESP) (based on its
`main` at `9fae27a`, 2026-11-10) that streams the **raw magnetometer samples** of SlimeVR WiFi
trackers to the server, so that a server with magnetometer fusion can stop the heading (yaw)
drift. The tracker's own fusion stays 6-axis.

Everything else is upstream's firmware: see
[upstream's README](https://github.com/SlimeVR/SlimeVR-Tracker-ESP/blob/main/README.md) and the
[SlimeVR documentation](https://docs.slimevr.dev/firmware/) for configuring, building and
supported hardware.

> **Status: not tested on hardware.** All PlatformIO environments compile, the code was
> reviewed, and the flashing script was tried in its dry-run mode and against a simulated flash
> only. See [Status per tracker type](#status-per-tracker-type) before flashing a tracker you
> rely on, and keep the backup the flashing script makes.

## Why

Upstream firmware sends no raw magnetometer data (the protocol's raw magnetometer packet 9 is
deprecated):

- **ICM-45686 / ICM-45605** trackers with a magnetometer on the IMU's auxiliary I2C bus (the
  QMC6309 on SlimeVR's own ICM-45686 trackers, or an IST8306) detect the magnetometer but never
  configure or read it: the I2C master writes used a read command and polling was a TODO.
- **BNO085 / BNO086 / BNO080** trackers fuse the magnetometer on the chip (Rotation Vector) when
  the server's magnetometer toggle is on, with the chip's own calibration and no way for the
  server to reject indoor disturbances.

The [magnet-slime fork of SlimeVR-Server](#server) calibrates and fuses raw magnetometer samples
on the PC (a full 3x3 calibration fitted against the IMU orientation, disturbance rejection, gyro
drift learning). This firmware gives it the samples.

## What this fork changes

| Change | Trackers | Commit |
|---|---|---|
| I2Cdev reads longer than 127 bytes no longer write before the caller's buffer (heap corruption). A general bug fix, independent of the rest | all, in practice ICM-45686/ICM-45605 (160-byte FIFO reads) | `Fix memory corruption in I2Cdev reads...` |
| The ICM-45 I2C master writes to the aux magnetometer work (write command, register + value in the write data), with a 2 ms timeout instead of endless busy-waits | ICM-45686, ICM-45605 | `Fix the ICM-45686 I2C master writes...` |
| Raw magnetometer streaming in packet 210, 50 Hz while moving, 10 Hz at rest | ICM-45686/ICM-45605 with QMC6309 or IST8306 on the aux bus | `Stream raw magnetometer samples from ICM-45686...` |
| Raw-stream mode for BNO08x: Game Rotation Vector only, magnetometer toggle reported as unsupported, the chip's Raw Magnetometer report streamed in packet 210 (**experimental**) | BNO085, BNO086, BNO080 | `Stream raw magnetometer samples from BNO08x...` |
| `scripts/flash-raw-mag.ps1` / `scripts/flash_raw_mag.py`: back up the whole flash, write only the application image, restore | all ESP8266 / ESP32 trackers | `Add a flashing script...` |
| CI also builds pushes to the `raw-magnetometer` branch | | `Build the raw-magnetometer branch...` |

Other IMUs (BMI160, BMI270, ICM-42688, LSM6DS*, MPU*, ICM-20948, BNO055) are unchanged: their
drivers have no magnetometer support (or, for ICM-20948 and MPU-9250, keep upstream's behaviour).

The Slime Motion Tracker fork also corrected the frame of the linear acceleration for IMUs
mounted at 90/270 degrees; upstream made the same fix in `ba17ec6` ("Apply proper sensor
correction to accelerometer", protocol version 23), so it is not repeated here.

### Packet 210 (RawMagnetometer)

Not part of the SlimeVR protocol. Sent like any other packet (also inside bundles), after the
usual header (packet type `210` as a big-endian u32, packet number u64 outside bundles):

| Field | Type |
|---|---|
| sensor id | u8 |
| x, y, z | int16 each, **big-endian** |

The values are raw counts in the magnetometer's own axes, uncalibrated: QMC6309/IST8306 data
registers as read, or the BNO08x Raw Magnetometer report (ADC counts, not affected by the chip's
own magnetometer calibration). The server fits gain, soft and hard iron and the axis mapping
against the IMU orientation, so units and axes do not matter.

Rates: ICM-45 trackers poll the magnetometer every 20 ms (50 Hz) and every 100 ms (10 Hz) while
the fusion's rest detection says the tracker is still; a sample equal to the previous one is not
sent (an IST8306 only measures at 10 Hz). BNO08x trackers get a report every 20 ms and send every
one, or one about every 100 ms while the chip's stability classifier says "on table" or
"stationary". A pending sample also triggers a send while the rotation does not change.

### Build option

`RAW_MAGNETOMETER_STREAM` in `src/debug.h`, **on by default in this fork**. To build upstream's
behaviour (magnetometer unused on ICM-45 trackers, on-chip magnetometer fusion available again on
BNO08x), add to `build_flags` in `platformio.ini` (there is a commented line for it):

```ini
  -DRAW_MAGNETOMETER_STREAM=false
```

## Which trackers it is for

- **SlimeVR's own trackers and DIY trackers with an ICM-45686 (or ICM-45605) and a QMC6309 or
  IST8306 on the IMU's auxiliary bus.** This is the main target.
- **BNO085/BNO086/BNO080 trackers**, experimentally (see the caveat below).
- Trackers with other IMUs gain nothing (but lose nothing either).

Build (or download) the firmware for the **same board environment** your tracker runs now (the
SlimeVR GUI shows the board type on the tracker's page): for SlimeVR's own trackers
`BOARD_SLIMEVR` or `BOARD_SLIMEVR_V1_2`, depending on the board revision. These use `IMU_AUTO`,
so the same build works for whichever supported IMU the board carries.

## Server

This firmware is meant for the **magnet-slime fork of SlimeVR-Server**
(<https://github.com/MocchiKon/magnet-slime>, branch `magnet-slime`). Its `docs/fork/MAGNETOMETER.md`
explains the server-side fusion; in short: turn on "Use magnetometer on all IMU trackers that
support it" (on by default in that fork), turn each tracker slowly in every direction once to
calibrate, and do your usual full reset.

With the **official SlimeVR server**:

- **ICM-45686 trackers gain nothing**: the official server drops packets of unknown types, so
  packet 210 is ignored; the tracker just spends a little power and air time on it. Rotation,
  acceleration and everything else work as with upstream firmware.
- **BNO08x trackers lose the on-chip magnetometer fusion**: they always use the Game Rotation
  Vector and report the magnetometer as unsupported, so the official server's magnetometer toggle
  has no effect. Use `-DRAW_MAGNETOMETER_STREAM=false` for such trackers if you stay with the
  official server.

magnet-slime's GUI offers this fork's releases (below) as firmware updates. The official SlimeVR
GUI offers the official firmware; installing it removes raw streaming (WiFi and calibration stay).

## Releases and versions

Releases are tagged `v<upstream firmware version>-mag.<n>`: the upstream release the branch is
based on and the fork's release number on it, e.g. `v0.7.4-mag.1` (`main` at `9fae27a` is three
commits after upstream's v0.7.4). The firmware reports the tag without its `v`, e.g.
`0.7.4-mag.1` (`scripts/get_git_commit.py` takes it from the tag on the built commit), so the
server shows which release a tracker runs. When the branch moves to a newer upstream release, the
number starts again at 1 (`v0.7.5-mag.1`).

Pushing such a tag to <https://github.com/MocchiKon/magnet-slime-tracker-esp> makes GitHub Actions
(`.github/workflows/actions.yml`, job `release`) build every environment and publish a release with
upstream's asset names: `BOARD_SLIMEVR-firmware.bin` and `BOARD_SLIMEVR_V1_2-firmware.bin`, which
magnet-slime's firmware update downloads, `<env>-firmware.bin` for every other environment, and
`SHA256SUMS.txt`. The job first checks that the two SlimeVR images report the tag's version.

Until the firmware has been tested on hardware, releases are published as **pre-releases**:
magnet-slime's firmware update skips pre-releases, so no tracker is offered untested firmware, and
the images can still be downloaded and flashed by hand. Once tested, set the repository variable
`FIRMWARE_FULL_RELEASE` to `true` (Settings, Secrets and variables, Actions, Variables) so new tags
become full releases, and turn a tested pre-release into one with
`gh release edit v0.7.4-mag.1 --prerelease=false --latest`. There is no `deploy.json` (upstream's
staged rollout): magnet-slime offers a full release without one to every tracker at once.

```
# on the commit to release, with the branch pushed
git tag -a v0.7.4-mag.1 -m "magnet-slime tracker firmware v0.7.4-mag.1"
git push origin v0.7.4-mag.1
```

Other tags still get upstream's draft release of the two SlimeVR images.

## Building

Same as upstream ([docs](https://docs.slimevr.dev/firmware/configuring-project.html)):
[PlatformIO](https://platformio.org/), then for example

```
pio run -e BOARD_SLIMEVR_V1_2
```

The image to flash is `.pio/build/<env>/firmware.bin`.

GitHub Actions (`.github/workflows/actions.yml`, upstream's workflow) builds every environment on
each push to the `raw-magnetometer` branch (and on pull requests and tags). The run's `binaries`
artifact contains `<env>-firmware.bin` for every environment; those files are the same
application images and can be flashed with the script below. (In a repository created with
GitHub's "Fork" button, workflows start disabled: enable them in the Actions tab.)

## Flashing with a backup

`scripts/flash-raw-mag.ps1` (Windows PowerShell 5.1 or PowerShell 7) is a thin wrapper around
`scripts/flash_raw_mag.py`: it creates a Python venv with esptool 5 in `scripts/.flash-venv`
(needs Python 3 with the `py` launcher, or `python` on the PATH) and passes the options on. The
work is done in Python because esptool is a Python program: its Python API lets the script do the
backup, the write and the checks in **one esptool session**, so the tracker stays in its
bootloader from the first read to the last write (its firmware cannot change the flash between
the backup and the write, and boards that need the boot button need it only once). The same
Python script runs on Linux and macOS (`python3 scripts/flash_raw_mag.py ...` with
`pip install "esptool>=5,<6"`).

```powershell
# See what would be done; opens no serial port
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 .pio\build\BOARD_SLIMEVR_V1_2\firmware.bin -DryRun

# Flash; without -Port the serial ports are listed and you pick one
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 BOARD_SLIMEVR_V1_2-firmware.bin -Port COM5
```

Options: `-Port`, `-Baud` (default 460800; use 115200 if reads fail), `-BackupDir` (default
`%USERPROFILE%\SlimeVR-tracker-backups`, outside the repository so a `git clean` cannot delete
it), `-Yes` (do not ask before writing), `-FlashSize` (if it cannot be detected), `-DryRun`,
and for the dry run only `-Chip` and `-PartitionTable`.

Plug in the tracker and switch it on. Boards whose flashing rules in `board-defaults.json` say
`needBootPress` (`BOARD_SLIMEVR`, `BOARD_SLIMEVR_V1_2`, `BOARD_SLIMEVR_DEV`) must be put in
download mode by hand, as for the SlimeVR GUI's firmware tool, and switched off and on after
flashing (`needManualReboot`). Close the SlimeVR server/GUI first so that it does not hold the
serial port.

What the script does:

1. Checks the firmware file: an ESP8266 PlatformIO image (eboot + application) or an ESP32-family
   application image; the chip it is built for must match the tracker. Merged/factory images and
   bootloaders are refused.
2. Connects and reads chip, MAC and flash size. Stops on flash encryption, secure boot or secure
   download mode. Ports of SlimeVR nRF receivers/trackers and other Nordic devices cannot be
   picked.
3. **Backs up the whole flash**: reads it twice and compares the SHA-256 of both reads; stops
   (writing nothing) if they differ, if the size is wrong or if the flash reads as one constant
   byte. The backup is `<chip>-<MAC>-<date>-<time>.bin` with a `.json` next to it (chip, MAC,
   size, SHA-256).
4. Writes **only the application image**:
   - **ESP8266 at `0x0`.** PlatformIO's ESP8266 `firmware.bin` is the eboot bootloader followed
     by the application and is uploaded at `0x0` (`write_flash 0x0 firmware.bin` in
     platform-espressif8266's `builder/main.py`). The sketch area ends below 1 MB; the LittleFS
     with the IMU calibration starts at `0x300000` on 4 MB boards (`eagle.flash.4m1m.ld`, the
     `esp12e` default; `0xEB000` for `BOARD_ESP01`'s `eagle.flash.1m64.ld`) and the SDK's
     WiFi settings are in the last 12 KiB of the flash. The script finds the LittleFS in the
     backup and stops if the image would reach it.
   - **ESP32 family into the first application partition** of the partition table read from the
     backup at `0x8000`: `factory` if there is one, else `ota_0`. Every ESP32 environment here
     uses Arduino-ESP32's `default.csv`: `nvs` (WiFi credentials) `0x9000`, `otadata` `0xE000`,
     `app0` (ota_0) **`0x10000`**, `app1` `0x150000`, `spiffs` (LittleFS with the calibration)
     `0x290000`, `coredump` `0x3F0000` (`board-defaults.json` also gives
     `applicationOffset: 65536` for these boards). Then `otadata` is rewritten with the bytes of
     Arduino's `boot_app0.bin` (select ota_0), as PlatformIO's upload does: a tracker updated
     over the air may be running from `app1`, and would otherwise keep starting the old firmware.
     The write is refused if the image does not fit the partition or would overlap NVS or the
     filesystem.
5. Verifies the written image (MD5 read back by esptool) and reads `otadata` back, resets the
   tracker and prints how to restore.

The flash mode, size and frequency bytes of the images are kept as built (`keep`).

## Restoring

```powershell
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 -Restore "$HOME\SlimeVR-tracker-backups\ESP8266-AABBCCDDEEFF-20261207-120000.bin" -Port COM5
```

This writes the backup back over the whole flash (bootloader, firmware, partition table, WiFi
credentials, calibration: everything as it was) and verifies it. It checks the backup's SHA-256,
chip and MAC against its `.json`, so a backup cannot be put on the wrong tracker by mistake. By
hand, with esptool 5 (the script prints this command too):

```
python -m esptool --port COM5 --baud 460800 write-flash 0x0 <backup.bin>
```

## Status per tracker type

Nothing here has been run on a tracker by this fork. "Compiles" means `ci/build.py` (the CI
build of every environment) succeeded locally with PlatformIO 6.2.

| Tracker | Compiles | On hardware | Notes |
|---|---|---|---|
| ICM-45686 + QMC6309 (SlimeVR `BOARD_SLIMEVR`/`BOARD_SLIMEVR_V1_2`, DIY ESP8266/ESP32 boards) | yes | **not tested** | The aux bus fix, the polling and packet 210 are ported from Slime Motion Tracker, where they run on a Wemos D1 mini with ICM-45686 + QMC6309 over I2C. Not tried over SPI (`BOARD_SLIMEVR_V1_2`'s first IMU), on ESP32 or on SlimeVR's boards |
| ICM-45686/ICM-45605 + IST8306 | yes | **not tested** | IST8306 is configured by upstream for 10 Hz; repeated samples are not sent |
| BNO085/BNO086/BNO080 | yes | **not tested anywhere** | New code. See the caveat below |
| Flashing script | n/a | **not tested** on a device | Dry run and a simulated flash (ESP8266 and ESP32/ESP32-C3 layouts, failed backup, wrong chip, restore) only |

### BNO08x caveat

- With the official server, a BNO08x tracker built with this fork has **no magnetometer at all**
  (no on-chip fusion, and the raw samples are ignored).
- The BNO080 library used by upstream parses only the first sensor report of each SHTP transfer.
  If the chip batches the raw magnetometer report together with another report, one of them is
  lost. How often that happens on real hardware is unknown.
- A raw report only comes when the basic report of the same sensor is on too (a note in the
  BNO080 library, and what SparkFun's raw readings example does), so the calibrated Magnetic
  Field report is enabled at the same 20 ms and ignored. Together that is about 100 more small
  I2C transfers per second from the chip.
- The raw magnetometer report's axes are the magnetometer's, not the BNO's rotation frame; the
  server's calibration fit handles that, as for any other magnetometer.

### Other notes

- Air time: up to 50 more small packets per second and sensor while moving, mostly in the same
  UDP bundle as the rotation.
- The fork's images are about 1 KiB larger than upstream's. The ESP32-C3 images are about
  1.20 MiB of the 1.25 MiB application partition, as upstream's. Upstream's
  `BOARD_GLOVE_IMU_SLIMEVR_DEV` image is already larger than that partition (1.29 MiB); the
  flashing script refuses it.
- `BOARD_WEMOSWROOM02` is an ESP8266 environment but has `applicationOffset: 65536` in upstream's
  `board-defaults.json`; the flashing script decides the offset from the chip and the image, not
  from that file.

## Credits

- [SlimeVR-Tracker-ESP](https://github.com/SlimeVR/SlimeVR-Tracker-ESP) by Eiren Rain and the
  SlimeVR contributors: everything this fork is built on.
- **Slime Motion Tracker by nicolas-riera**: the ICM-45686 aux bus fix, the raw magnetometer
  packet 210 and its rates, the I2Cdev heap corruption fix and the idea of the backup-first
  flashing helper come from Slime Motion Tracker's patched copy of this firmware and its
  `tools/flash_tracker.py`, reused with its author's permission.

## License

Same as upstream: MIT or Apache 2.0 at your option, see `LICENSE-MIT` and `LICENSE-APACHE`.
