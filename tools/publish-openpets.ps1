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

$deltaZip = $null
if (($man.PSObject.Properties.Name -contains 'delta') -and $man.delta) {
  $deltaZip = Join-Path $Root ("release\" + $man.delta.file)
  if (-not (Test-Path $deltaZip)) { Fail "增量包不存在：$deltaZip（重新跑 build.ps1）" }
  $dSha = (Get-FileHash $deltaZip -Algorithm SHA256).Hash.ToLower()
  if ($dSha -ne [string]$man.delta.sha256) { Fail '增量包的 sha256 与清单不符，重新跑 build.ps1' }
  if ([long]$man.delta.size -ne (Get-Item $deltaZip).Length) { Fail '增量包的 size 与清单不符' }
  $dMB = [math]::Round((Get-Item $deltaZip).Length / 1MB, 2)
  Info "增量包 $($man.delta.file)（$dMB MB，from v$($man.delta.base)）"
}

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
$assets = @($zip, $setup)
if ($deltaZip) { $assets += $deltaZip }
& gh release upload $tag $assets --repo $Repo --clobber
if ($LASTEXITCODE -ne 0) { Fail '上传补丁包/安装包失败' }

Info "上传清单 -> $tag/manifest.json"
& gh release upload $tag $mPath --repo $Repo --clobber
if ($LASTEXITCODE -ne 0) { Fail '上传清单失败' }

Start-Sleep -Seconds 2
Info '线上校验'
$check = @'
import json, sys, urllib.request

repo, tag, ver, delta_file = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 直连，忽略失效的代理变量
base = "https://github.com/%s/releases/download/%s" % (repo, tag)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "OpenPets-Publish/1.0"})
    return opener.open(req, timeout=60).read()


def head_size(url):
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "OpenPets-Publish/1.0"})
    with opener.open(req, timeout=60) as r:
        return int(r.headers.get("Content-Length") or 0)


man = json.loads(fetch(base + "/manifest.json").decode("utf-8-sig"))
if str(man.get("version")) != ver:
    raise SystemExit("tag 清单版本是 %r，不是 %s" % (man.get("version"), ver))

# 客户端真正读的是 latest 别名，必须同步更新（否则老用户永远收不到新版）
latest = json.loads(fetch("https://github.com/%s/releases/latest/download/manifest.json" % repo).decode("utf-8-sig"))
if str(latest.get("version")) != ver:
    raise SystemExit("latest 清单版本是 %r，不是 %s（确认这是最新正式 release，而不是草稿/预发布）"
                     % (latest.get("version"), ver))

full_url = man.get("url") or (base + "/" + str(man.get("file")))
full_size = head_size(full_url)
if full_size != int(man.get("size") or -1):
    raise SystemExit("全量补丁大小 %s 与清单 %s 不符" % (full_size, man.get("size")))

delta_line = "-"
if delta_file != "-":
    d = man.get("delta") or {}
    d_url = d.get("url") or (base + "/" + str(d.get("file")))
    d_size = head_size(d_url)
    if d_size != int(d.get("size") or -1):
        raise SystemExit("增量补丁大小 %s 与清单 %s 不符" % (d_size, d.get("size")))
    delta_line = "delta=%s size=%s base=%s" % (d.get("file"), d_size, d.get("base"))

print("latest=%s full=%s size=%s %s" % (latest.get("version"), full_url, full_size, delta_line))
'@
$python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }
$checkFile = Join-Path $env:TEMP 'openpets_release_check.py'
[IO.File]::WriteAllText($checkFile, $check, (New-Object Text.UTF8Encoding $false))
$deltaArg = '-'
if ($deltaZip) { $deltaArg = [string]$man.delta.file }
& $python $checkFile $Repo $tag $ver $deltaArg
if ($LASTEXITCODE -ne 0) { Fail '线上校验失败' }
Remove-Item $checkFile -Force -ErrorAction SilentlyContinue
Ok "$ver 已发布到 GitHub Release $tag：安装包、补丁包与清单均已上线"
