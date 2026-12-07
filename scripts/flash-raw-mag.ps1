<#
.SYNOPSIS
Backs up an ESP tracker's flash, then writes only the firmware application image.

.DESCRIPTION
Thin wrapper around flash_raw_mag.py (next to this script): creates a Python venv
with esptool 5 if needed (scripts\.flash-venv, or -VenvDir), then runs the Python
script with the options below. Works with Windows PowerShell 5.1 and PowerShell 7.

Steps: detect the chip, back up the whole flash (read twice, SHA-256 compared,
stops if they differ), write only the application image (ESP8266: 0x0, ESP32: the
first app partition, then blank otadata), verify, reset, print how to restore.
WiFi credentials and the IMU calibration stay on the tracker.

.PARAMETER Firmware
Firmware .bin: .pio\build\<env>\firmware.bin or <env>-firmware.bin from the CI
artifacts. Not a merged/factory image.

.PARAMETER Restore
A backup made by this script: written back to the whole flash instead.

.PARAMETER Port
Serial port, e.g. COM5. Without it the ports are listed and you choose one.

.PARAMETER DryRun
Prints every esptool step without opening any serial port.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 .pio\build\BOARD_SLIMEVR\firmware.bin -DryRun

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 BOARD_SLIMEVR-firmware.bin -Port COM5

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\flash-raw-mag.ps1 -Restore "$HOME\SlimeVR-tracker-backups\ESP8266-AABBCCDDEEFF-20261207-120000.bin" -Port COM5
#>
[CmdletBinding()]
param(
	[Parameter(Position = 0)][string]$Firmware,
	[string]$Restore,
	[string]$Port,
	[int]$Baud = 0,
	[string]$BackupDir,
	[switch]$DryRun,
	[switch]$Yes,
	[string]$Chip,
	[string]$FlashSize,
	[string]$PartitionTable,
	[string]$VenvDir
)

# Not 'Stop': Windows PowerShell 5.1 would turn any stderr output of python/pip into
# a terminating error. Failures are checked through $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyScript = Join-Path $scriptDir 'flash_raw_mag.py'
if (-not $VenvDir) {
	$VenvDir = Join-Path $scriptDir '.flash-venv'
}
$venvPython = Join-Path $VenvDir 'Scripts\python.exe'

function Find-BasePython {
	$py = Get-Command py -ErrorAction SilentlyContinue
	if ($py) {
		return @($py.Source, '-3')
	}
	$python = Get-Command python -ErrorAction SilentlyContinue
	if ($python -and $python.Source -notlike '*WindowsApps*') {
		return @($python.Source)
	}
	throw 'Python 3 not found. Install it from https://www.python.org/ (with the "py" launcher) and try again.'
}

if (-not (Test-Path $venvPython)) {
	$base = Find-BasePython
	Write-Host "Creating a Python venv for esptool in $VenvDir ..."
	$baseArgs = @()
	if ($base.Count -gt 1) {
		$baseArgs = $base[1..($base.Count - 1)]
	}
	& $base[0] @baseArgs -m venv $VenvDir
	if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
		throw "Could not create the venv in $VenvDir"
	}
}

# esptool 5 (the script uses its Python API); installed or upgraded if missing
& $venvPython -c "import sys, esptool; sys.exit(0 if esptool.__version__.startswith('5.') else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
	Write-Host 'Installing esptool 5 into the venv ...'
	& $venvPython -m pip install --disable-pip-version-check --no-cache-dir --quiet 'esptool>=5,<6'
	if ($LASTEXITCODE -ne 0) {
		throw 'pip could not install esptool'
	}
}

$pyArgs = @($pyScript)
if ($Firmware) { $pyArgs += $Firmware }
if ($Restore) { $pyArgs += @('--restore', $Restore) }
if ($Port) { $pyArgs += @('--port', $Port) }
if ($Baud -gt 0) { $pyArgs += @('--baud', [string]$Baud) }
if ($BackupDir) { $pyArgs += @('--backup-dir', $BackupDir) }
if ($DryRun) { $pyArgs += '--dry-run' }
if ($Yes) { $pyArgs += '--yes' }
if ($Chip) { $pyArgs += @('--chip', $Chip) }
if ($FlashSize) { $pyArgs += @('--flash-size', $FlashSize) }
if ($PartitionTable) { $pyArgs += @('--partition-table', $PartitionTable) }

& $venvPython @pyArgs
exit $LASTEXITCODE
