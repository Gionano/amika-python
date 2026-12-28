param([switch]$Installer, [string]$CodecCandidate, [string]$IsccPath, [switch]$Release)
$ErrorActionPreference = 'Stop'
if ($Release -and -not $CodecCandidate) {
    throw 'Release builds require -CodecCandidate pointing to a staged LGPL PyAV build.'
}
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
$taskPreviousCodecNotices = $env:AMIKA_PYAV_NOTICES
$taskBundleRoot = Join-Path $taskRoot 'dist'
$taskPyInstallerArgs = @()
$taskAuditArgs = @()
if ($CodecCandidate) {
    $taskCodecRoot = (Resolve-Path -LiteralPath $CodecCandidate).Path
    foreach ($relative in @('site/av', 'site/av.libs', 'notices/BUILD.json',
                            'notices/LICENSE.md', 'notices/COPYING.LGPLv2.1',
                            'notices/winpthreads-COPYING.txt')) {
        if (-not (Test-Path -LiteralPath (Join-Path $taskCodecRoot $relative))) {
            throw "Codec candidate is incomplete. Missing $relative."
        }
    }
    $taskCandidateBuildRoot = Join-Path $taskRoot '.local/codec-candidate-bundle'
    $taskBundleRoot = Join-Path $taskCandidateBuildRoot 'dist'
    $taskPyInstallerArgs = @('--distpath', $taskBundleRoot, '--workpath',
        (Join-Path $taskCandidateBuildRoot 'build'))
    $taskAuditArgs = @('--codec-candidate', $taskCodecRoot)
}
try {
    # Do not collect incompatible DLLs from editor tools, Poppler, or other
    # ambient software. Qt resolves its own libraries via PyInstaller's hooks.
    $env:PATH = @((Join-Path $taskRoot '.venv/Scripts'), $taskBasePython,
        (Join-Path $taskBasePython 'DLLs'), (Join-Path $env:SystemRoot 'System32'),
        $env:SystemRoot) -join ';'
    Remove-Item Env:PYTHONPATH, Env:PYTHONHOME, Env:AMIKA_PYAV_NOTICES -ErrorAction SilentlyContinue
    if ($CodecCandidate) {
        $env:PYTHONPATH = Join-Path $taskCodecRoot 'site'
        $env:AMIKA_PYAV_NOTICES = Join-Path $taskCodecRoot 'notices'
    }
    $ErrorActionPreference = 'Continue'
    $taskSpecArgs = @('packaging/amika.spec')
    if ($Release) { $taskSpecArgs += @('--', '--release') }
    & $taskPython -m PyInstaller --noconfirm --clean @taskPyInstallerArgs @taskSpecArgs 2>&1 | ForEach-Object { $_.ToString() }
    $taskBuildExitCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $taskPreviousPreference
    $env:PATH = $taskPreviousPath
    $env:PYTHONPATH = $taskPreviousPythonPath
    $env:PYTHONHOME = $taskPreviousPythonHome
    $env:AMIKA_PYAV_NOTICES = $taskPreviousCodecNotices
}
if ($taskBuildExitCode -ne 0) { throw 'Prototype bundling failed.' }
$taskBundle = Join-Path $taskBundleRoot 'Amika'
if ($Release) { $taskAuditArgs += '--release' }
& $taskPython (Join-Path $taskRoot 'scripts/check_bundle.py') $taskBundle @taskAuditArgs
if ($LASTEXITCODE -ne 0) { throw 'Prototype bundle inspection failed.' }
if ($CodecCandidate) {
    & $taskPython -B (Join-Path $taskRoot 'scripts/audit_codecs.py') (Join-Path $taskBundle '_internal') --codec-candidate $taskCodecRoot
    if ($LASTEXITCODE -ne 0) { throw 'Live codec DLL audit failed.' }
}
if ($Installer) {
    $taskCompilerPath = $null
    if ($IsccPath) {
        $taskCompilerPath = (Resolve-Path -LiteralPath $IsccPath).Path
    } else {
        $taskCompiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($taskCompiler) { $taskCompilerPath = $taskCompiler.Source }
    }
    if (-not $taskCompilerPath) { throw 'Inno Setup compiler is unavailable. The directory prototype is built; install/configure ISCC on the build machine or pass -IsccPath to compile the installer source.' }
    $taskInstallerArgs = @()
    if ($CodecCandidate) {
        $taskInstallerArgs += @("/DBundleDir=$taskBundle", "/O$taskCandidateBuildRoot")
    }
    if ($Release) {
        $taskInstallerArgs += '/DReleaseBuild'
    }
    & $taskCompilerPath @taskInstallerArgs packaging/amika.iss
    if ($LASTEXITCODE -ne 0) { throw 'Prototype installer compilation failed.' }
}
