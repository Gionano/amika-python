param([switch]$Installer, [string]$CodecCandidate, [string]$IsccPath, [switch]$Release,
      [string]$OutputName, [string]$CandidateVersion)
$ErrorActionPreference = 'Stop'
if ($Release -and -not $CodecCandidate) {
    throw 'Release builds require -CodecCandidate pointing to a staged LGPL PyAV build.'
}
if ($CandidateVersion -and ($Release -or -not $OutputName -or -not $CodecCandidate)) {
    throw 'Version-only update tests require a named prototype output and an audited codec candidate.'
}
$taskRoot = Split-Path -Parent $PSScriptRoot
$taskSource = $taskRoot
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
$taskVersion = & $taskPython -B -c "import runpy,tomllib; print(runpy.run_path('src/amika/__init__.py')['__version__']); assert tomllib.load(open('pyproject.toml','rb'))['project']['version']==runpy.run_path('src/amika/__init__.py')['__version__']"
if ($LASTEXITCODE -ne 0 -or $taskVersion -notmatch '^\d+\.\d+\.\d+$') { throw 'Mismatched application versions.' }
if (-not (Select-String -LiteralPath 'packaging/amika.iss' -SimpleMatch ('#define AppVersion "' + $taskVersion + '"') -Quiet)) {
    throw 'Mismatched installer and application versions.'
}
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
    if ($OutputName) {
        if ($OutputName -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,70}$') { throw 'Invalid build name.' }
        $taskCandidateBuildRoot = Join-Path $taskRoot ('.local/' + $OutputName)
    }
    $taskBundleRoot = Join-Path $taskCandidateBuildRoot 'dist'
    $taskPyInstallerArgs = @('--distpath', $taskBundleRoot, '--workpath',
        (Join-Path $taskCandidateBuildRoot 'build'))
    $taskAuditArgs = @('--codec-candidate', $taskCodecRoot)
}
if ($CandidateVersion) {
    $taskSource = Join-Path $taskCandidateBuildRoot 'source'
    & $taskPython -B scripts/prepare_update.py candidate --version $CandidateVersion --root $taskSource
    if ($LASTEXITCODE -ne 0) { throw 'Cannot stage update candidate. Use a fresh output name.' }
    $taskVersion = $CandidateVersion
}
try {
    # Do not collect incompatible DLLs from editor tools, Poppler, or other
    # ambient software. Qt resolves its own libraries via PyInstaller's hooks.
    $env:PATH = @((Join-Path $taskRoot '.venv/Scripts'), $taskBasePython,
        (Join-Path $taskBasePython 'DLLs'), (Join-Path $env:SystemRoot 'System32'),
        $env:SystemRoot) -join ';'
    Remove-Item Env:PYTHONPATH, Env:PYTHONHOME, Env:AMIKA_PYAV_NOTICES -ErrorAction SilentlyContinue
    $env:PYTHONPATH = Join-Path $taskSource 'src'
    if ($CodecCandidate) {
        $env:PYTHONPATH += ';' + (Join-Path $taskCodecRoot 'site')
        $env:AMIKA_PYAV_NOTICES = Join-Path $taskCodecRoot 'notices'
    }
    $ErrorActionPreference = 'Continue'
    & $taskPython -B -m PyInstaller --noconfirm --clean @taskPyInstallerArgs (Join-Path $taskSource 'packaging/updater.spec') 2>&1 | ForEach-Object { $_.ToString() }
    if ($LASTEXITCODE -ne 0) { throw 'Updater bundling failed.' }
    $taskSpecArgs = @((Join-Path $taskSource 'packaging/amika.spec'))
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
& $taskPython -B (Join-Path $taskSource 'scripts/check_bundle.py') $taskBundle @taskAuditArgs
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
    $taskInstallerArgs = @("/DAppVersion=$taskVersion")
    if ($CodecCandidate) {
        $taskInstallerArgs += @("/DBundleDir=$taskBundle", "/O$taskCandidateBuildRoot")
    }
    if ($Release) {
        $taskInstallerArgs += '/DReleaseBuild'
    }
    & $taskCompilerPath @taskInstallerArgs (Join-Path $taskSource 'packaging/amika.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Prototype installer compilation failed.' }
}
