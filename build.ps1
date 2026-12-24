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

# ---------- 2. 生成补丁 zip ----------
New-Item -ItemType Directory -Path 'release' -Force | Out-Null
$zipName = "OpenPets-patch-$ver.zip"
$zipPath = Join-Path 'release' $zipName
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }

# 补丁包里不放：用户数据、日志、缓存
$exclude = @('*.log', '*.env', 'pending.json')
$distFiles = Get-ChildItem 'dist\OpenPets' -Recurse -File | Where-Object {
  $rel = $_.FullName.Substring((Resolve-Path 'dist\OpenPets').Path.Length + 1)
  $skip = $false
  foreach ($pat in $exclude) { if ($rel -like $pat) { $skip = $true } }
  if ($rel -like '__pycache__*' -or $rel -like '*\__pycache__\*') { $skip = $true }
  -not $skip
}
Info "补丁包含 $($distFiles.Count) 个文件"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::Open($zipPath, 'Create')
try {
  foreach ($f in $distFiles) {
    $rel = $f.FullName.Substring((Resolve-Path 'dist\OpenPets').Path.Length + 1).Replace('\', '/')
    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f.FullName, $rel, 'Optimal') | Out-Null
  }
} finally { $zip.Dispose() }

$sizeMB = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
$sha = (Get-FileHash $zipPath -Algorithm SHA256).Hash.ToLower()
Ok "补丁包：release\$zipName ($sizeMB MB，sha256 $($sha.Substring(0,12))…)"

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
$manifestPath = Join-Path 'release' 'manifest.json'
[IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
Ok "清单：release\manifest.json（版本 $ver）"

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
