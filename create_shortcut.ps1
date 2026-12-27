$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PythonwExe = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
$Launcher = Join-Path $ProjectRoot "launch.pyw"
$IconPath = Join-Path $ProjectRoot "data\meetnotes.ico"

if (-not (Test-Path $PythonwExe)) {
    throw "Missing virtualenv pythonw.exe at $PythonwExe"
}

Push-Location $ProjectRoot
try {
    & $PythonExe -c "from pathlib import Path; from app.desktop import ensure_app_icon; ensure_app_icon(Path(r'$IconPath'))"
} finally {
    Pop-Location
}

$WshShell = New-Object -ComObject WScript.Shell
$Targets = @(
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "MeetNotes.lnk"),
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\MeetNotes.lnk")
)

foreach ($LinkPath in $Targets) {
    $Parent = Split-Path -Parent $LinkPath
    if (-not (Test-Path $Parent)) {
        New-Item -ItemType Directory -Path $Parent -Force | Out-Null
    }
    $Shortcut = $WshShell.CreateShortcut($LinkPath)
    $Shortcut.TargetPath = $PythonwExe
    $Shortcut.Arguments = "`"$Launcher`""
    $Shortcut.WorkingDirectory = $ProjectRoot
    $Shortcut.IconLocation = $IconPath
    $Shortcut.Description = "MeetNotes local meeting notes"
    $Shortcut.Save()
    Write-Output "Created shortcut: $LinkPath"
}
