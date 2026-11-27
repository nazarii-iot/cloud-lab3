param([string]$Profile = 'lab1-admin')
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:AWS_PROFILE = $Profile
$env:AWS_DEFAULT_REGION = 'eu-north-1'
$env:AWS_REGION = 'eu-north-1'
$env:AWS_PAGER = ''
function Run-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command failed with exit code $LASTEXITCODE" }
}
Run-Checked aws @('sts','get-caller-identity')
Run-Checked python @('-m','pip','install','-r','emulator/requirements.txt')
Run-Checked python @('scripts/build.py')
Run-Checked terraform @('-chdir=terraform','init')
Run-Checked terraform @('-chdir=terraform','validate')
# Do not implicitly destroy a database that did succeed in a previous version.
if (Test-Path 'terraform/terraform.tfstate') {
    $StateResources = & terraform -chdir=terraform state list
    if ($LASTEXITCODE -ne 0) { throw 'Could not read existing Terraform state.' }
    if ($StateResources -contains 'aws_rds_cluster.db' -or $StateResources -contains 'aws_rds_cluster_instance.writer') {
        throw 'Old RDS cluster exists in state. Stop: migrate or explicitly destroy it before switching to Express. Do not delete state.'
    }
}
Run-Checked terraform @('-chdir=terraform','apply')
Run-Checked python @('scripts/configure.py')
Write-Host 'Ready: python emulator/emulator.py --duration 300'
