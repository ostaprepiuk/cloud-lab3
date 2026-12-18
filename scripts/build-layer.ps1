# Builds the Lambda layer with the PostgreSQL driver (pg8000, pure Python) -> build\layer.zip
# Run once before `terraform apply` (and after changing requirements-layer.txt):
#   powershell -ExecutionPolicy Bypass -File scripts\build-layer.ps1
$ErrorActionPreference = "Continue"
$Repo  = Split-Path -Parent $PSScriptRoot
$Layer = Join-Path $Repo "build\layer\python"
if (Test-Path (Join-Path $Repo "build\layer")) { Remove-Item -Recurse -Force (Join-Path $Repo "build\layer") }
New-Item -ItemType Directory -Force $Layer | Out-Null

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $py) { throw "Python not found. Install Python 3 (to drive D) and re-run." }

# pure-Python wheels only -> the same files work on Lambda (Linux, arm64)
& $py -m pip install --no-cache-dir --no-compile --disable-pip-version-check --only-binary=:all: `
  -r (Join-Path $Repo "functions\requirements-layer.txt") --target $Layer
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# Amazon RDS root certificates, so the functions verify the database TLS certificate
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try {
  Invoke-WebRequest "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem" `
    -OutFile (Join-Path $Layer "rds-ca-bundle.pem") -UseBasicParsing
} catch { Write-Host "Could not download RDS CA bundle: TLS will be used without certificate verification" -ForegroundColor Yellow }
Get-ChildItem $Layer -Directory -Filter __pycache__ -Recurse | Remove-Item -Recurse -Force

# zip with python/ at the root (forward slashes inside the archive, as Lambda expects)
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = Join-Path $Repo "build\layer.zip"
if (Test-Path $zip) { Remove-Item $zip }
[IO.Compression.ZipFile]::CreateFromDirectory((Join-Path $Repo "build\layer"), $zip, [IO.Compression.CompressionLevel]::Optimal, $false)
Write-Host "Layer ready: $zip ($([Math]::Round((Get-Item $zip).Length / 1MB, 1)) MB)" -ForegroundColor Green
