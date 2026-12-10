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
# NVIDIA cards get the CUDA build: on an RTX 4060 it writes about 25% faster than Vulkan and reads prompts
# about 4x faster. CUDA 13 needs driver 580 or newer; other graphics cards use Vulkan.
$backend = 'vulkan'
$nvidia = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
if ($nvidia) {
    $driver = (& $nvidia.Source --query-gpu=driver_version --format=csv,noheader 2>$null | Select-Object -First 1)
    if ($driver -and [int]($driver.Trim().Split('.')[0]) -ge 580) { $backend = 'cuda' }
}
$assets = @{
    vulkan = @{ 'llama-b13101-bin-win-vulkan-x64.zip' = '48bc017923cc5ea55587de306ffabb9197af9df288eeb91b043df110f67ad578' }
    cuda = @{ 'llama-b13101-bin-win-cuda-13.5-x64.zip' = '1391a1ffcfc7955835d8adda2ab9615cc557b9bea63d999709e0b8a9ab6b10c3'
              'cudart-llama-bin-win-cuda-13.5-x64.zip' = 'c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba' }
}
$marker = Join-Path $runtime 'backend.txt'
$installed = if (Test-Path -LiteralPath $marker) { (Get-Content -LiteralPath $marker).Trim() } else { 'vulkan' }
if (!(Test-Path -LiteralPath $server) -or $installed -ne $backend) {
    $staging = "$runtime.new"
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
    $null = New-Item -ItemType Directory -Path $staging
    foreach ($asset in $assets[$backend].Keys) {
        $download = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString() + '.zip')
        try {
            & curl.exe -fLsS --retry 4 -o $download "https://github.com/ggml-org/llama.cpp/releases/download/b13101/$asset"
            if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $download).Hash -ne $assets[$backend][$asset]) {
                throw 'Windows engine download failed verification.'
            }
            Expand-Archive -LiteralPath $download -DestinationPath $staging -Force
        } finally {
            if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download }
        }
    }
    Set-Content -LiteralPath (Join-Path $staging 'backend.txt') -Value $backend
    if (Test-Path -LiteralPath $runtime) { Remove-Item -LiteralPath $runtime -Recurse -Force }
    Move-Item -LiteralPath $staging -Destination $runtime
}
& $server --version
if ($LASTEXITCODE) { throw 'The Windows engine could not start.' }
& (Join-Path $PSScriptRoot 'download-model.ps1')
& $python $app --make-icon
if ($LASTEXITCODE) { throw 'The desktop runtime could not load.' }
# The qwen-local terminal command: a small launcher in a folder on the user's PATH.
$bin = Join-Path $env:LOCALAPPDATA 'QwenLocal\bin'
& $python (Join-Path $PSScriptRoot 'make_launcher.py') $bin
if ($LASTEXITCODE) { throw 'Could not create the qwen-local command.' }
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';') -notcontains $bin) {
    [Environment]::SetEnvironmentVariable('Path', (@($userPath, $bin) | Where-Object { $_ }) -join ';', 'User')
}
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
Write-Output 'READY. Open Qwen Local from Start or the desktop, or type qwen-local in a new terminal.'
