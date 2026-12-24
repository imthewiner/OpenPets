# OpenPets 发布：把安装包、补丁包与清单发布到 GitHub Release，并做线上校验
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish-openpets.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish-openpets.ps1 -CheckOnly
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish-openpets.ps1 -Notes "更新说明"
#
# 发布通道：
#   https://github.com/imthewiner/OpenPets/releases/latest/download/manifest.json
#   https://github.com/imthewiner/OpenPets/releases/download/v<版本>/OpenPets-patch-<版本>.zip
#
# 约定：先传补丁包与安装包，最后传 manifest.json（否则客户端会拿到指向不存在文件的清单）。
# 需要本机已安装并登录 GitHub CLI（gh auth login）。

param(
  [switch]$CheckOnly,
  [string]$Notes = '',
  [string]$Repo = 'imthewiner/OpenPets'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location -LiteralPath $Root

function Info($m) { Write-Host "· $m" }
function Ok($m) { Write-Host "✓ $m" -ForegroundColor Green }
function Fail($m) { Write-Host "✗ $m" -ForegroundColor Red; exit 1 }

$mPath = Join-Path $Root 'release\manifest.json'
if (-not (Test-Path $mPath)) { Fail 'release\manifest.json 不存在，先跑 build.ps1' }
$man = ConvertFrom-Json ([IO.File]::ReadAllText($mPath, (New-Object Text.UTF8Encoding $false)))
$ver = [string]$man.version
$tag = "v$ver"
$zip = Join-Path $Root ("release\" + $man.file)
$setup = Join-Path $Root "release\OpenPets-Setup-$ver.exe"
if (-not (Test-Path $zip)) { Fail "补丁包不存在：$zip" }
if (-not (Test-Path $setup)) { Fail "安装包不存在：$setup（先跑 build.ps1 -Installer）" }

$sizeMB = [math]::Round((Get-Item $zip).Length / 1MB, 2)
$sha = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
Info "版本 $ver，补丁 $($man.file)（$sizeMB MB），安装包 $(Split-Path -Leaf $setup)"
if ($sha -ne [string]$man.sha256) { Fail "清单里的 sha256 与文件不符，重新跑 build.ps1" }
if ([long]$man.size -ne (Get-Item $zip).Length) { Fail "清单里的 size 与补丁包不符，重新跑 build.ps1" }

if ($CheckOnly) {
  Ok '本地文件与清单一致（仅检查，未上传）'
  exit 0
}

# Windows PowerShell 5.1 下原生命令的 stderr（如 gh 的 release not found）会触发
# NativeCommandError；发布阶段改由显式检查 $LASTEXITCODE 判定失败。
$ErrorActionPreference = 'Continue'

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { Fail '找不到 GitHub CLI（gh）' }
& gh auth status 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Fail 'gh 未登录，先执行 gh auth login' }

$body = $Notes
if (-not $body) { $body = [string]$man.notes }
if (-not $body) { $body = "OpenPets $tag" }

Info "检查 GitHub Release $tag（$Repo）"
& gh release view $tag --repo $Repo --json tagName 2>$null | Out-Null
$exists = ($LASTEXITCODE -eq 0)
if (-not $exists) {
  Info "创建 GitHub Release $tag"
  & gh release create $tag --repo $Repo --target main --title "OpenPets $tag" --notes $body
  if ($LASTEXITCODE -ne 0) { Fail '创建 GitHub Release 失败' }
}

Info "上传补丁包与安装包 -> $tag"
& gh release upload $tag $zip $setup --repo $Repo --clobber
if ($LASTEXITCODE -ne 0) { Fail '上传补丁包/安装包失败' }

Info "上传清单 -> $tag/manifest.json"
& gh release upload $tag $mPath --repo $Repo --clobber
if ($LASTEXITCODE -ne 0) { Fail '上传清单失败' }

Start-Sleep -Seconds 2
Info '线上校验'
$check = @'
import json, sys, urllib.request
repo, tag, ver = sys.argv[1], sys.argv[2], sys.argv[3]
base = "https://github.com/%s/releases/download/%s" % (repo, tag)
req = urllib.request.Request(base + "/manifest.json", headers={"User-Agent": "OpenPets-Publish/1.0"})
with urllib.request.urlopen(req, timeout=60) as r:
    data = json.loads(r.read().decode("utf-8-sig"))
if str(data.get("version")) != ver:
    raise SystemExit("线上清单版本是 %r，不是 %s" % (data.get("version"), ver))
url = data.get("url") or (base + "/" + str(data.get("file")))
req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "OpenPets-Publish/1.0"})
with urllib.request.urlopen(req, timeout=60) as r:
    length = int(r.headers.get("Content-Length") or 0)
if length != int(data.get("size") or -1):
    raise SystemExit("线上补丁大小 %s 与清单 %s 不符" % (length, data.get("size")))
print("manifest=%s patch=%s size=%s" % (data.get("version"), url, length))
'@
$python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }
$checkFile = Join-Path $env:TEMP 'openpets_release_check.py'
[IO.File]::WriteAllText($checkFile, $check, (New-Object Text.UTF8Encoding $false))
& $python $checkFile $Repo $tag $ver
if ($LASTEXITCODE -ne 0) { Fail '线上校验失败' }
Remove-Item $checkFile -Force -ErrorAction SilentlyContinue
Ok "$ver 已发布到 GitHub Release $tag：安装包、补丁包与清单均已上线"
