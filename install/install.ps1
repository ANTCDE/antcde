<#
Install antcde on Windows from a GitHub Release of ANTCDE/antcde.

  powershell -ExecutionPolicy Bypass -c "irm https://github.com/ANTCDE/antcde/releases/latest/download/install.ps1 | iex"
  powershell -ExecutionPolicy Bypass -File install.ps1
  powershell -ExecutionPolicy Bypass -File install.ps1 -Version 0.3.0 -Claude -Env production
  powershell -ExecutionPolicy Bypass -File install.ps1 -NoClaude -NoPrompt   # unattended

Downloads the public release files (Invoke-WebRequest); no GitHub account
needed. When that fails and the GitHub CLI is installed, gh release download
is tried instead (e.g. for a private fork in ANTCDE_REPO). Offline: put
latest.json, SHA256SUMS and antcde-<version>-windows-x64.zip next to this
script, or set ANTCDE_INSTALL_SOURCE to a folder that holds them.

Installs into %LOCALAPPDATA%\antcde\<version>, with %LOCALAPPDATA%\antcde\current
pointing at it, and puts that folder on the user PATH.
#>
param(
    [string]$Version = "",
    [switch]$Claude,
    [switch]$NoClaude,
    [switch]$NoPrompt,
    [string]$Env = ""
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Setting($name, $default) {
    $value = [Environment]::GetEnvironmentVariable("ANTCDE_$name")
    if ($value) { return $value }
    return $default
}
$Repo = Setting "REPO" "ANTCDE/antcde"
$DownloadBase = Setting "DOWNLOAD_BASE" "https://github.com/$Repo/releases"
$AntcdeHome = Setting "HOME" (Join-Path $env:LOCALAPPDATA "antcde")
$Platform = "windows-x64"
$Version = $Version.TrimStart("v")
if ($Version) { $ReleaseUrl = "$DownloadBase/download/v$Version" } else { $ReleaseUrl = "$DownloadBase/latest/download" }
# Windows PowerShell 5.1 may default to TLS 1.0, which GitHub refuses.
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }

function Fail($message) { Write-Error "antcde install: $message"; exit 1 }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("antcde-" + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $source = Setting "INSTALL_SOURCE" $null
    if (-not $source -and $PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "latest.json"))) {
        $source = $PSScriptRoot
    }

    function Fetch($file) {
        $out = Join-Path $tmp $file
        if ($source) {
            $path = Join-Path $source $file
            if (-not (Test-Path $path)) { Fail "$file not found in $source" }
            Copy-Item $path $out
            return
        }
        try {
            Invoke-WebRequest -Uri "$ReleaseUrl/$file" -OutFile $out -UseBasicParsing
            return
        } catch {
            $why = $_.Exception.Message
        }
        if (Get-Command gh -ErrorAction SilentlyContinue) {
            $ghArgs = @("release", "download")
            if ($Version) { $ghArgs += "v$Version" }
            $ghArgs += @("--repo", $Repo, "--pattern", $file, "--dir", $tmp, "--clobber")
            try { & gh @ghArgs; if ($LASTEXITCODE -eq 0) { return } } catch { }
        }
        Fail ("could not download $file from $ReleaseUrl ($why). Check the version and your connection, " +
              "or download latest.json, SHA256SUMS and antcde-<version>-$Platform.zip from the release page " +
              "next to this script.")
    }

    Fetch "latest.json"
    Fetch "SHA256SUMS"
    $latest = Get-Content (Join-Path $tmp "latest.json") -Raw | ConvertFrom-Json
    $release = $latest.version
    if (-not $release) { Fail "no version in latest.json" }
    if ($Version -and $Version -ne $release) { Fail "asked for $Version, but the release files are for $release" }
    $archive = "antcde-$release-$Platform.zip"
    Write-Host "Installing antcde $release for $Platform"
    Fetch $archive

    # --- checksum ---
    $expected = (Get-Content (Join-Path $tmp "SHA256SUMS") |
                 Where-Object { ($_ -split "\s+")[1] -eq $archive } |
                 ForEach-Object { ($_ -split "\s+")[0] }) | Select-Object -First 1
    if (-not $expected) { Fail "$archive is not listed in SHA256SUMS" }
    $actual = (Get-FileHash -Algorithm SHA256 (Join-Path $tmp $archive)).Hash.ToLower()
    if ($expected.ToLower() -ne $actual) { Fail "checksum mismatch for $archive (expected $expected, got $actual)" }
    Write-Host "Checksum ok"

    # --- install ---
    $target = Join-Path $AntcdeHome $release
    if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    # Downloaded files carry the internet zone mark; SmartScreen then warns about the unsigned build.
    Unblock-File (Join-Path $tmp $archive)
    Expand-Archive -Path (Join-Path $tmp $archive) -DestinationPath $target -Force
    Get-ChildItem -Recurse $target | Unblock-File
    $current = Join-Path $AntcdeHome "current"
    if (Test-Path $current) { (Get-Item $current).Delete() }
    New-Item -ItemType Junction -Path $current -Target (Join-Path $target "antcde") | Out-Null
    $antcde = Join-Path $current "antcde.exe"
    & $antcde version | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "the installed antcde does not start" }
    Write-Host "Installed $(& $antcde version) in $target"
    Write-Host "Command: $antcde"
    Write-Host ("If Windows SmartScreen or Defender blocks antcde.exe: choose 'More info' > 'Run anyway'; " +
                "this build is not code-signed yet.")

    # --- PATH ---
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    if (-not ($userPath -split ";" | Where-Object { $_ -eq $current })) {
        [Environment]::SetEnvironmentVariable("Path", ($userPath.TrimEnd(";") + ";" + $current).TrimStart(";"), "User")
        Write-Host "Added $current to your PATH; open a new terminal to use 'antcde'"
    }

    # --- Claude ---
    $connect = $Claude.IsPresent
    if (-not $Claude.IsPresent -and -not $NoClaude.IsPresent -and -not $NoPrompt.IsPresent) {
        $reply = Read-Host "Connect antcde to Claude Code / Claude Desktop now? [y/N]"
        $connect = $reply -match "^(y|yes|j|ja)$"
    }
    if ($connect) {
        if (Get-Command claude -ErrorAction SilentlyContinue) {
            try { & claude mcp remove --scope user antcde *> $null } catch { }
            & claude mcp add --scope user antcde -- $antcde mcp serve
            Write-Host "Claude Code: antcde added (user scope)"
        } else {
            Write-Host "Claude Code not found; later: claude mcp add --scope user antcde -- `"$antcde`" mcp serve"
        }
        & $antcde mcp desktop-config --command $antcde --write
    }

    # --- environment and token ---
    if (-not $Env -and -not $NoPrompt.IsPresent) {
        $Env = Read-Host "Environment to use (e.g. production, alpha; empty = later)"
    }
    if ($Env) {
        & $antcde env use $Env
        if ($LASTEXITCODE -ne 0) { Write-Host "Run later: antcde env use <environment>" }
    }
    Write-Host ""
    Write-Host "Next: antcde auth token add   (stores your ANT API token in Windows Credential Manager)"
    Write-Host "Then: antcde auth whoami"
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
