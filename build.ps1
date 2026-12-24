# OpenPets 本地打包脚本
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1            # 打包 + 生成补丁包
#   powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1 -Installer # 额外编译安装包（需要 Inno Setup 6）
#   powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1 -SkipBuild  # 只重打补丁 zip
#
# 产物：
#   dist\OpenPets\OpenPets.exe          绿色版目录（可直接运行）
#   release\OpenPets-patch-<版本>.zip   增量补丁包（只含变动文件；首次是全量）
#   release\manifest.json               更新清单（发布时上传到 GitHub Release）
#   release\OpenPets-Setup-<版本>.exe   安装包（-Installer 时）

param(
  [switch]$Installer,
  [switch]$SkipBuild,
  [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

function Info($m) { Write-Host "· $m" }
function Ok($m) { Write-Host "✓ $m" -ForegroundColor Green }
function Fail($m) { Write-Host "✗ $m" -ForegroundColor Red; exit 1 }

$verFile = Join-Path $Root 'version.json'
if (-not (Test-Path $verFile)) { Fail 'version.json 不存在' }
$cfg = ConvertFrom-Json ([IO.File]::ReadAllText($verFile, (New-Object Text.UTF8Encoding $false)))
$ver = [string]$cfg.version
Info "版本 $ver"

if (-not $Python) {
  $Python = Join-Path $Root '.venv\Scripts\python.exe'
  if (-not (Test-Path $Python)) { Fail "找不到虚拟环境：$Python（先跑 python -m venv .venv && .venv\Scripts\pip install -r requirements.txt pyinstaller）" }
}

# ---------- 1. PyInstaller ----------
if (-not $SkipBuild) {
  Info '清理旧产物'
  foreach ($d in @('build', 'dist')) {
    if (Test-Path $d) { Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue }
  }
  Info 'PyInstaller 打包中（首次约 3-8 分钟）'
  $prevPref = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  & $Python -m PyInstaller openpets.spec --noconfirm --clean 2>&1 | Tee-Object -FilePath 'build-openpets.log' | Select-Object -Last 5
  $pyCode = $LASTEXITCODE
  $ErrorActionPreference = $prevPref
  if ($pyCode -ne 0) { Fail 'PyInstaller 失败，详见 build-openpets.log' }
  if (-not (Test-Path 'dist\OpenPets\OpenPets.exe')) { Fail '没有生成 dist\OpenPets\OpenPets.exe' }
  Ok '打包完成：dist\OpenPets\OpenPets.exe'
}

# ---------- 2. 生成补丁 zip（全量 + 增量） ----------
New-Item -ItemType Directory -Path 'release' -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
$distRoot = (Resolve-Path 'dist\OpenPets').Path

function Compare-Version($a, $b) {
  $pa = @($a -split '\.'); $pb = @($b -split '\.')
  $n = [Math]::Max($pa.Count, $pb.Count)
  for ($i = 0; $i -lt $n; $i++) {
    $x = 0; $y = 0
    if ($i -lt $pa.Count) { [void][int]::TryParse([string]$pa[$i], [ref]$x) }
    if ($i -lt $pb.Count) { [void][int]::TryParse([string]$pb[$i], [ref]$y) }
    if ($x -lt $y) { return -1 }
    if ($x -gt $y) { return 1 }
  }
  return 0
}

function Get-Sha256($path) {
  $sha = [Security.Cryptography.SHA256]::Create()
  $fs = [IO.File]::OpenRead($path)
  try { return ([BitConverter]::ToString($sha.ComputeHash($fs))).Replace('-', '').ToLower() }
  finally { $fs.Close(); $sha.Dispose() }
}

function Get-ZipHashes($zipPath) {
  $map = @{}
  $zip = [IO.Compression.ZipFile]::OpenRead($zipPath)
  try {
    foreach ($e in $zip.Entries) {
      if ($e.FullName.EndsWith('/')) { continue }
      $s = $e.Open()
      $sha = [Security.Cryptography.SHA256]::Create()
      try { $map[$e.FullName] = ([BitConverter]::ToString($sha.ComputeHash($s))).Replace('-', '').ToLower() }
      finally { $s.Close(); $sha.Dispose() }
    }
  } finally { $zip.Dispose() }
  return $map
}

# 补丁包里不放：用户数据、日志、缓存
$exclude = @('*.log', '*.env', 'pending.json')
$distFiles = Get-ChildItem 'dist\OpenPets' -Recurse -File | Where-Object {
  $rel = $_.FullName.Substring($distRoot.Length + 1)
  $skip = $false
  foreach ($pat in $exclude) { if ($rel -like $pat) { $skip = $true } }
  if ($rel -like '__pycache__*' -or $rel -like '*\__pycache__\*') { $skip = $true }
  -not $skip
}

# ---- 2.1 当前版本文件哈希 ----
$current = @{}
foreach ($f in $distFiles) {
  $rel = $f.FullName.Substring($distRoot.Length + 1).Replace('\', '/')
  $current[$rel] = Get-Sha256 $f.FullName
}

# ---- 2.2 找增量基线：release\hashes\v*.json 里版本号小于当前的最大者 ----
$hashDir = Join-Path $Root 'release\hashes'
New-Item -ItemType Directory -Path $hashDir -Force | Out-Null
$baseVer = $null
$baseMap = $null
foreach ($c in @(Get-ChildItem $hashDir -Filter 'v*.json' -ErrorAction SilentlyContinue)) {
  $v = $c.BaseName.Substring(1)
  if ((Compare-Version $v $ver) -ge 0) { continue }
  if ($baseVer -and (Compare-Version $v $baseVer) -le 0) { continue }
  $baseVer = $v
  $baseMap = (ConvertFrom-Json ([IO.File]::ReadAllText($c.FullName, (New-Object Text.UTF8Encoding $false)))).files
}
# 没有哈希文件时，用上一个版本的全量补丁包反推（首次启用增量时用得上）
if (-not $baseMap) {
  foreach ($z in @(Get-ChildItem 'release' -Filter 'OpenPets-patch-*.zip' -ErrorAction SilentlyContinue)) {
    $v = $z.BaseName -replace '^OpenPets-patch-', ''
    if ((Compare-Version $v $ver) -ge 0) { continue }
    if ($baseVer -and (Compare-Version $v $baseVer) -le 0) { continue }
    Info "从旧补丁包推导基线：$($z.Name)"
    $baseVer = $v
    $baseMap = Get-ZipHashes $z.FullName
  }
}

# ---- 2.3 全量补丁包 ----
$zipName = "OpenPets-patch-$ver.zip"
$zipPath = Join-Path 'release' $zipName
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
Info "全量补丁包含 $($distFiles.Count) 个文件"
$zip = [IO.Compression.ZipFile]::Open($zipPath, 'Create')
try {
  foreach ($f in $distFiles) {
    $rel = $f.FullName.Substring($distRoot.Length + 1).Replace('\', '/')
    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f.FullName, $rel, 'Optimal') | Out-Null
  }
} finally { $zip.Dispose() }
$sizeMB = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
$sha = (Get-FileHash $zipPath -Algorithm SHA256).Hash.ToLower()
Ok "全量补丁：release\$zipName ($sizeMB MB，sha256 $($sha.Substring(0,12))…)"

# ---- 2.4 增量补丁包（只含相对基线的改动文件；version.json 必须带上） ----
$delta = $null
if ($baseMap) {
  $changed = @()
  foreach ($rel in $current.Keys) {
    if (-not $baseMap.ContainsKey($rel)) { $changed += $rel; continue }
    if ([string]$baseMap[$rel] -ne [string]$current[$rel]) { $changed += $rel }
  }
  # 版本号文件永远打包（哪怕内容没变），否则客户端更新后版本号不涨，会反复触发更新
  foreach ($rel in $current.Keys) {
    if (([IO.Path]::GetFileName($rel)) -eq 'version.json' -and ($changed -notcontains $rel)) {
      $changed += $rel
    }
  }
  if ($changed.Count -gt 0 -and $changed.Count -lt $current.Count) {
    $deltaName = "OpenPets-delta-$ver-from-$baseVer.zip"
    $deltaPath = Join-Path 'release' $deltaName
    if (Test-Path $deltaPath) { Remove-Item $deltaPath -Force }
    $dzip = [IO.Compression.ZipFile]::Open($deltaPath, 'Create')
    try {
      foreach ($rel in $changed) {
        $full = Join-Path $distRoot ($rel.Replace('/', '\'))
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($dzip, $full, $rel, 'Optimal') | Out-Null
      }
    } finally { $dzip.Dispose() }
    $delta = [ordered]@{
      base   = $baseVer
      file   = $deltaName
      url    = "https://github.com/imthewiner/OpenPets/releases/download/v$ver/$deltaName"
      size   = (Get-Item $deltaPath).Length
      sha256 = (Get-FileHash $deltaPath -Algorithm SHA256).Hash.ToLower()
      files  = $changed
    }
    $dMB = [math]::Round($delta.size / 1MB, 2)
    Ok "增量补丁：release\$deltaName（$($changed.Count) 个文件，$dMB MB，相对 v$baseVer）"
  } else {
    Info "与 v$baseVer 相比没有可差分的文件，本次只发全量"
  }
} else {
  Info '没有找到增量基线，本次只发全量补丁'
}

# ---- 2.5 记下本版本哈希，作为下次增量基线 ----
$hashJson = [ordered]@{ version = $ver; files = $current }
$hashPath = Join-Path $hashDir "v$ver.json"
[IO.File]::WriteAllText($hashPath, ($hashJson | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
Info "基线哈希：release\hashes\v$ver.json（$($current.Count) 个文件）"

# ---------- 3. 写清单 ----------
$notes = ''
if ($cfg.PSObject.Properties.Name -contains 'notes') { $notes = [string]$cfg.notes }
$manifest = [ordered]@{
  version    = $ver
  productName = $cfg.productName
  file       = $zipName
  url        = "https://github.com/imthewiner/OpenPets/releases/download/v$ver/$zipName"
  size       = (Get-Item $zipPath).Length
  sha256     = $sha
  notes      = $notes
  publishedAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
}
if ($delta) { $manifest.delta = $delta }
$manifestPath = Join-Path 'release' 'manifest.json'
[IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding $false))
Ok "清单：release\manifest.json（版本 $ver$(if ($delta) { "，含增量 from v$baseVer" } else { '' })）"

# ---------- 4. 安装包 ----------
if ($Installer) {
  $iscc = @(
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe'
  ) | Where-Object { Test-Path $_ } | Select-Object -First 1

  $makensis = @(
    'C:\Users\lenovo\AppData\Local\electron-builder\Cache\nsis\nsis-3.0.4.1\Bin\makensis.exe',
    'C:\Program Files (x86)\NSIS\makensis.exe',
    'C:\Program Files\NSIS\makensis.exe'
  ) | Where-Object { Test-Path $_ } | Select-Object -First 1

  $nsi = Join-Path $Root 'installer\openpets.nsi'
  if (Test-Path $nsi) {
    # nsi 里的版本号同步
    $t = [IO.File]::ReadAllText($nsi, [Text.Encoding]::UTF8)
    $t = $t -replace '!define APPVERSION ".*"', "!define APPVERSION `"$ver`""
    [IO.File]::WriteAllText($nsi, $t, (New-Object Text.UTF8Encoding $true))
  }

  if ($makensis) {
    Info "编译 NSIS 安装包（$makensis）"
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $makensis $nsi 2>&1 | Select-Object -Last 4
    $nsisCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    if ($nsisCode -ne 0) { Fail 'NSIS 编译失败' }
    Ok "安装包：release\OpenPets-Setup-$ver.exe"
  } elseif ($iscc) {
    $iss = Join-Path $Root 'installer\openpets.iss'
    $t = [IO.File]::ReadAllText($iss, [Text.Encoding]::UTF8)
    $t = $t -replace '#define AppVersion ".*"', "#define AppVersion `"$ver`""
    [IO.File]::WriteAllText($iss, $t, (New-Object Text.UTF8Encoding $true))
    Info '编译 Inno Setup 安装包'
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $iscc $iss 2>&1 | Select-Object -Last 3
    $isccCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    if ($isccCode -ne 0) { Fail 'Inno Setup 编译失败' }
    Ok "安装包：release\OpenPets-Setup-$ver.exe"
  } else {
    Fail '没找到 NSIS 或 Inno Setup；NSIS 可直接用 electron-builder 缓存里的 makensis，或 winget install JRSoftware.InnoSetup'
  }
}

Write-Host ''
Ok '本地打包完成。下一步：tools\publish-openpets.ps1 发布到 GitHub Release'
