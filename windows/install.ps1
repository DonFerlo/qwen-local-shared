$ErrorActionPreference = 'Stop'
$runtime = Join-Path $PSScriptRoot 'runtime'
$server = Join-Path $runtime 'llama-server.exe'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$app = Join-Path $PSScriptRoot 'app.py'
if (!(Test-Path -LiteralPath $python)) {
    & py -3.13 -m venv (Join-Path $PSScriptRoot '.venv')
    if ($LASTEXITCODE) { throw 'Install 64-bit Python 3.13 with the Python launcher for Windows.' }
}
& $python -m pip install --no-cache-dir -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE) { throw 'Could not install desktop dependencies.' }
if (!(Test-Path -LiteralPath $server)) {
    $asset = 'llama-b13101-bin-win-vulkan-x64.zip'
    $download = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString() + '.zip')
    try {
        & curl.exe -fLsS --retry 4 -o $download "https://github.com/ggml-org/llama.cpp/releases/download/b13101/$asset"
        if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $download).Hash -ne '48bc017923cc5ea55587de306ffabb9197af9df288eeb91b043df110f67ad578') {
            throw 'Windows engine download failed verification.'
        }
        Expand-Archive -LiteralPath $download -DestinationPath $runtime -Force
    } finally {
        if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download }
    }
}
& $server --version
if ($LASTEXITCODE) { throw 'The Windows engine could not start.' }
& (Join-Path $PSScriptRoot 'download-model.ps1')
& $python $app --make-icon
if ($LASTEXITCODE) { throw 'The desktop runtime could not load.' }
$shell = New-Object -ComObject WScript.Shell
foreach ($directory in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('DesktopDirectory'))) {
    $shortcut = $shell.CreateShortcut((Join-Path $directory 'Qwen Local.lnk'))
    $shortcut.TargetPath = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
    $shortcut.Arguments = '"' + $app + '"'
    $shortcut.WorkingDirectory = $PSScriptRoot
    $shortcut.IconLocation = (Join-Path $env:LOCALAPPDATA 'QwenLocal\QwenLocal.ico') + ',0'
    $shortcut.Description = 'Private offline chat with Qwen4 35B'
    $shortcut.Save()
}
Write-Output 'READY. Open Qwen Local from Start or the desktop.'
