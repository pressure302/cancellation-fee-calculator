$ErrorActionPreference = "Stop"

$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppPath = Join-Path $AppDir "cancel_fee_calculator.pyw"
$Pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source

if (-not (Test-Path -LiteralPath $Pythonw)) {
    $PythonLauncher = (Get-Command py.exe -ErrorAction SilentlyContinue).Source
    if ($PythonLauncher) {
        $PythonHome = & $PythonLauncher -3 -c "import sys; import pathlib; print(pathlib.Path(sys.executable).with_name('pythonw.exe'))"
        if ($PythonHome -and (Test-Path -LiteralPath $PythonHome)) {
            $Pythonw = $PythonHome
        }
    }
}

if (-not $Pythonw) {
    throw "pythonw.exe was not found. Install Python 3 and make sure it is available on PATH."
}

$Desktop = [Environment]::GetFolderPath("Desktop")
$CancelFeesFolder = Join-Path $Desktop "Cancel Fees"
$ShortcutPath = Join-Path $Desktop "Cancellation Fee Calculator.lnk"

New-Item -ItemType Directory -Force -Path $CancelFeesFolder | Out-Null

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $Pythonw
$Shortcut.Arguments = "`"$AppPath`""
$Shortcut.WorkingDirectory = $AppDir
$Shortcut.Description = "Cancellation Fee Calculator"
$Shortcut.Save()

Write-Host "Created shortcut: $ShortcutPath"
Write-Host "Created account folder: $CancelFeesFolder"
