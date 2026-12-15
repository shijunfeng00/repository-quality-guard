# rqgtest cross-language bootstrap: discovery, toolchain doctor and verified offline installer.
param(
    [string]$Project = (Get-Location).Path,
    [string]$Language = 'auto',
    [string]$Offline = '',
    [switch]$DryRun,
    [switch]$Doctor
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Project -PathType Container)) { throw 'project directory does not exist' }
$Project = (Resolve-Path -LiteralPath $Project).Path
if ($Offline -and -not (Test-Path -LiteralPath $Offline -PathType Container)) { throw 'offline directory does not exist' }
$valid = @('python','c','cpp','java','ts','js','go','rust')
$ignored = @('.git', 'node_modules', '.venv', 'venv', 'target', 'build', 'dist', '.gradle', 'vendor', '.next', '__pycache__', '.tox', '.rqgtest')
# Explicit traversal rather than unrestricted -Recurse: generated/vendor trees
# may contain unrelated manifests and may be arbitrarily large.
$stack = [System.Collections.Generic.Stack[string]]::new()
$stack.Push($Project)
$names = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$extensions = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
while ($stack.Count -gt 0) {
    $folder = $stack.Pop()
    foreach ($entry in Get-ChildItem -LiteralPath $folder -Force -ErrorAction Stop) {
        if ($entry.PSIsContainer) {
            if ($entry.Name -notin $ignored -and -not $entry.Attributes.HasFlag([System.IO.FileAttributes]::ReparsePoint)) { $stack.Push($entry.FullName) }
        } elseif ($entry -is [System.IO.FileInfo]) {
            [void]$names.Add($entry.Name)
            if ($entry.Name -notlike '*.d.ts') { [void]$extensions.Add($entry.Extension) }
        }
    }
}
function HasName([string]$name) { return $names.Contains($name) }
function HasExt([string]$ext) { return $extensions.Contains($ext) }
if ($Language -eq 'auto') {
    $detected = [System.Collections.Generic.List[string]]::new()
    if ((HasName 'pyproject.toml') -or (HasName 'setup.py')) { $detected.Add('python') }
    if (HasExt '.c') { $detected.Add('c') }
    if ((HasExt '.cpp') -or (HasExt '.cc') -or (HasExt '.cxx')) { $detected.Add('cpp') }
    if ((HasName 'pom.xml') -or (HasName 'build.gradle') -or (HasName 'build.gradle.kts')) { $detected.Add('java') }
    if (((HasName 'tsconfig.json') -or (HasExt '.ts') -or (HasExt '.tsx')) -and ((HasName 'package.json') -or (HasName 'tsconfig.json'))) { $detected.Add('ts') }
    if (HasName 'package.json') {
        if (-not (HasName 'tsconfig.json') -or (HasExt '.js') -or (HasExt '.jsx') -or (HasExt '.mjs') -or (HasExt '.cjs')) { $detected.Add('js') }
    }
    if ((HasName 'go.mod') -or (HasName 'go.work')) { $detected.Add('go') }
    if (HasName 'Cargo.toml') { $detected.Add('rust') }
    $languages = @($detected)
} elseif ($Language -eq 'all') { $languages = $valid }
else { $languages = @($Language.Split(',')) }
$languages = @($languages | Select-Object -Unique)
if (-not $languages.Count) { throw 'no supported language detected (HTML/CSS alone requires no SDK); specify -Language explicitly' }
foreach ($value in $languages) {
    if ($value -cnotin $valid) { throw "unsupported language: $value" }
}
Write-Output 'rqgtest install plan'
Write-Output "project: $Project"
Write-Output "languages: $($languages -join ',')"
if ($Offline) { Write-Output "offline source: $Offline" }
if ($Doctor) {
    $missing = $false
    function CheckTool([string]$lang, [string]$name) {
        if (Get-Command $name -ErrorAction SilentlyContinue) {
            Write-Output "tool: $lang $name OK"
        } else {
            Write-Output "tool: $lang $name MISSING"
            $script:missing = $true
        }
    }
    foreach ($lang in $languages) {
        switch ($lang) {
            'python' { CheckTool python python; CheckTool python pip }
            'c' { if (Get-Command cl -ErrorAction SilentlyContinue) { CheckTool c cl } elseif (Get-Command gcc -ErrorAction SilentlyContinue) { CheckTool c gcc } else { CheckTool c clang } }
            'cpp' { if (Get-Command cl -ErrorAction SilentlyContinue) { CheckTool cpp cl } elseif (Get-Command g++ -ErrorAction SilentlyContinue) { CheckTool cpp 'g++' } else { CheckTool cpp 'clang++' } }
            'java' { CheckTool java javac; CheckTool java java }
            'ts' { CheckTool ts node; CheckTool ts npm }
            'js' { CheckTool js node; CheckTool js npm }
            'go' { CheckTool go go }
            'rust' { CheckTool rust rustc; CheckTool rust cargo }
        }
    }
    if ($missing) { Write-Output 'status: INCOMPLETE (toolchain missing; nothing installed; no tests counted)'; exit 4 }
    if ($Offline) {
        & python (Join-Path $PSScriptRoot 'scripts/offline_bundle.py') $Offline --language ($languages -join ',')
        if ($LASTEXITCODE -ne 0) { exit 3 }
        Write-Output 'status: TOOLS_PRESENT_BUNDLE_VERIFIED (SDK not installed by doctor)'; exit 0
    }
    Write-Output 'status: TOOLS_PRESENT (installation and SDK validation not implied)'; exit 0
}
if ($DryRun) { Write-Output 'status: DRY_RUN (no files changed; SDK dependencies not installed)'; exit 0 }
if (-not $Offline) { throw 'online installation not yet enabled; supply -Offline with a verified native bundle' }
$script = Join-Path $PSScriptRoot 'scripts/install_offline.py'
& python $script --project $Project --bundle $Offline --language ($languages -join ',')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
