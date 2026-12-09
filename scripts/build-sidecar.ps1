# Reusable, isolated prismxxt sidecar build.
$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..'))
# --onedir, never --onefile: the one-file bootloader unpacks itself into %TEMP%
# before any Python code runs, and a machine that blocks an unsigned executable
# from writing there kills the sidecar at startup (PYI "Could not create
# temporary directory!"). The directory layout never needs a temporary unpack.
$flags = @('--noconfirm','--clean','--onedir','--console',
  '--name','studyflow-bridge','--paths','src',
  '--collect-all','keyring',
  # keyring's optional test suite is not a runtime credential backend.
  # Keep all actual keyring backends; exclude only bundled test code.
  '--exclude-module','keyring.testing','--exclude-module','pytest',
  '--hidden-import','dotenv','--hidden-import','websocket',
  '--distpath','packaging/sidecar','--workpath','build/pyinstaller',
  '--specpath','build/specs','packaging/bridge_entry.py')
Remove-Item -LiteralPath (Join-Path $PSScriptRoot '..\packaging\sidecar\studyflow-bridge.exe') -Force -ErrorAction SilentlyContinue
python -m PyInstaller @flags
if ($LASTEXITCODE -ne 0) { throw 'Standalone prismxxt sidecar build failed' }
$bridge = Join-Path $PSScriptRoot '..\packaging\sidecar\studyflow-bridge\studyflow-bridge.exe'
if (-not (Test-Path -LiteralPath $bridge -PathType Leaf)) {
  throw 'Standalone prismxxt sidecar is missing'
}
& $bridge --xuexitong-env-check
if ($LASTEXITCODE -ne 0) { throw 'Frozen Xuexitong automation runtime check failed' }
Write-Host '[OK] xuexitong-env-check'
function Invoke-JsonlProbe([string]$requestJson) {
  $lines = @($requestJson | & $bridge)
  if ($LASTEXITCODE -ne 0) { throw 'Frozen prismxxt JSONL IPC process failed' }
  if ($lines.Count -ne 1) { throw 'Frozen prismxxt JSONL IPC must emit exactly one response line' }
  try { return ($lines[0] | ConvertFrom-Json -ErrorAction Stop) }
  catch { throw 'Frozen prismxxt JSONL IPC returned invalid JSON' }
}

$ping = Invoke-JsonlProbe '{"id":"packaging-probe","version":1,"operation":"ping"}'
if ($ping.id -cne 'packaging-probe' -or -not $ping.ok -or $ping.data.service -cne 'studyflow') {
  throw 'Frozen prismxxt ping contract mismatch'
}

# Exercise a real local settings handler: request/response contract only,
# no school credentials and no remote platform contact.
$settings = Invoke-JsonlProbe '{"id":"packaging-settings","version":1,"operation":"xuexitong.settings.get"}'
if ($settings.id -cne 'packaging-settings' -or -not $settings.ok -or
    $settings.data.PSObject.Properties.Name -notcontains 'playback_speed') {
  throw 'Frozen prismxxt local settings JSONL contract mismatch'
}
$unknown = Invoke-JsonlProbe '{"id":"packaging-retired","version":1,"operation":"yuketang.settings.get"}'
if ($unknown.id -cne 'packaging-retired' -or $unknown.ok -or $unknown.error -cne 'UNKNOWN_OPERATION') {
  throw 'A removed platform IPC was unexpectedly restored'
}
Write-Host '[READY] Frozen Xuexitong automation, browser bridge and JSONL output verified without server access.'
