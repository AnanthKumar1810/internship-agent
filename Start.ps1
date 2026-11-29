
param([ValidateSet('serve','demo','check','sync-evidence')][string]$Mode='serve')

$ErrorActionPreference='Stop'
Push-Location $PSScriptRoot
try {
    $tool = Get-Command tectonic -ErrorAction SilentlyContinue
    $pythonApp = Get-Command python -ErrorAction SilentlyContinue
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    $bundledPython = if ($tool) {
        Join-Path (Get-Item -LiteralPath $tool.Source).Directory.Parent.Parent.FullName 'python\python.exe'
    }
    $pythonArgs = @()

    if ($bundledPython -and (Test-Path -LiteralPath $bundledPython)) {
        $python = $bundledPython
    } elseif ($pythonApp -and $pythonApp.Source -notlike '*\WindowsApps\python.exe') {
        $python = $pythonApp.Source
    } elseif ($pyLauncher) {
        $python = $pyLauncher.Source
        $pythonArgs = @('-3')
    } else {
        throw 'Install Python 3.11 or newer, then run this launcher again.'
    }

    $dependencies = Join-Path $PSScriptRoot '.private\python'
    if (!(Test-Path -LiteralPath (Join-Path $dependencies 'ready'))) {
        & $python @pythonArgs -m pip install --disable-pip-version-check --target $dependencies -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
        Set-Content -LiteralPath (Join-Path $dependencies 'ready') -Value 'ready'
    }
    $env:PYTHONPATH = $dependencies
    & $python @pythonArgs -m agent.main $Mode
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
