param([string]$Profile = 'lab1-admin')
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:AWS_PROFILE = $Profile
$env:AWS_DEFAULT_REGION = 'eu-north-1'
$env:AWS_REGION = 'eu-north-1'
$env:AWS_PAGER = ''
if (-not (Test-Path .build/functions)) {
    python scripts/build.py
    if ($LASTEXITCODE -ne 0) { throw 'Lambda package build failed.' }
}
terraform -chdir=terraform destroy
if ($LASTEXITCODE -ne 0) { throw 'Terraform destroy failed. Check the error and rerun.' }
Remove-Item emulator/config.local.json -ErrorAction SilentlyContinue
Write-Host 'Cloud resources destroyed. Existing lab1 IAM user and budget were not managed or removed.'
