param([switch]$Installer)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $taskRoot
$env:TEMP = Join-Path $taskRoot '.local/tmp'
$env:TMP = $env:TEMP
$env:PYINSTALLER_CONFIG_DIR = Join-Path $taskRoot '.local/pyinstaller-cache'
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
# Windows PowerShell 5 treats redirected native stderr as an ErrorRecord.
# PyInstaller logs normal progress there; use the process exit code for failure.
$taskPreviousPreference = $ErrorActionPreference
$taskPython = Join-Path $taskRoot '.venv/Scripts/python.exe'
$taskBasePython = & $taskPython -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Cannot locate the build interpreter.' }
$taskPreviousPath = $env:PATH
$taskPreviousPythonPath = $env:PYTHONPATH
$taskPreviousPythonHome = $env:PYTHONHOME
try {
    # Do not collect incompatible DLLs from editor tools, Poppler, or other
    # ambient software. Qt resolves its own libraries via PyInstaller's hooks.
    $env:PATH = @((Join-Path $taskRoot '.venv/Scripts'), $taskBasePython,
        (Join-Path $taskBasePython 'DLLs'), (Join-Path $env:SystemRoot 'System32'),
        $env:SystemRoot) -join ';'
    Remove-Item Env:PYTHONPATH, Env:PYTHONHOME -ErrorAction SilentlyContinue
    $ErrorActionPreference = 'Continue'
    & $taskPython -m PyInstaller --noconfirm --clean packaging/amika.spec 2>&1 | ForEach-Object { $_.ToString() }
    $taskBuildExitCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $taskPreviousPreference
    $env:PATH = $taskPreviousPath
    $env:PYTHONPATH = $taskPreviousPythonPath
    $env:PYTHONHOME = $taskPreviousPythonHome
}
if ($taskBuildExitCode -ne 0) { throw 'Prototype bundling failed.' }
& $taskPython (Join-Path $taskRoot 'scripts/check_bundle.py') (Join-Path $taskRoot 'dist/Amika')
if ($LASTEXITCODE -ne 0) { throw 'Prototype bundle inspection failed.' }
if ($Installer) {
    $taskCompiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if (-not $taskCompiler) { throw 'Inno Setup compiler is unavailable. The directory prototype is built; install/configure ISCC on the build machine to compile the installer source.' }
    & $taskCompiler.Source packaging/amika.iss
    if ($LASTEXITCODE -ne 0) { throw 'Prototype installer compilation failed.' }
}
