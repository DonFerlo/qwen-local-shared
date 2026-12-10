$ErrorActionPreference = 'Stop'
$directory = Join-Path $PSScriptRoot '../models/UD-IQ4_XS'
# Shard 2 is byte-identical in every quant up to 4-bit; reuse an earlier UD-IQ2_XS download instead of fetching 11.5 GB.
$previous = Join-Path $PSScriptRoot '../models/UD-IQ2_XS'
$urls = Get-Content (Join-Path $directory 'urls.txt') | Where-Object { $_ -like 'https://*' }
$sizes = @{
    'Qwen4-35B-A3B-abliterated-UD-IQ4_XS-00001-of-00002.gguf' = 20516282464
    'Qwen4-35B-A3B-abliterated-UD-IQ4_XS-00002-of-00002.gguf' = 11520258240
}
# Serialize setup runs so a second installer cannot write into an active transfer.
$mutex = [Threading.Mutex]::new($false, 'Local\QwenLocalModelDownload')
try {
    try { $null = $mutex.WaitOne() } catch [Threading.AbandonedMutexException] {}
    foreach ($line in Get-Content (Join-Path $directory 'SHA256SUMS.txt')) {
        $digest, $name = $line.Trim() -split '\s+', 2
        $path = Join-Path $directory $name
        $earlier = Join-Path $previous ($name -replace 'UD-IQ4_XS', 'UD-IQ2_XS')
        if (!(Test-Path -LiteralPath $path) -and $name -like '*-00002-of-*' -and (Test-Path -LiteralPath $earlier) -and
                (Get-FileHash -LiteralPath $earlier -Algorithm SHA256).Hash -eq $digest) {
            Write-Output "Reusing $name from UD-IQ2_XS"
            $null = New-Item -ItemType HardLink -Path $path -Target (Resolve-Path -LiteralPath $earlier)
        }
        if (!(Test-Path -LiteralPath $path)) {
            $url = $urls | Where-Object { $_.EndsWith("/$name") }
            if (!$url) { throw "Missing URL for $name" }
            $size = if (Test-Path -LiteralPath "$path.partial") { (Get-Item -LiteralPath "$path.partial").Length } else { 0 }
            if ($size -lt $sizes[$name]) {
                Write-Output "Downloading $name"
                & curl.exe --fail --location --silent --show-error --retry 12 --retry-all-errors --continue-at - --output "$path.partial" $url
                if ($LASTEXITCODE) { throw "Download interrupted. Run this script again to resume." }
            }
            if ((Get-FileHash -LiteralPath "$path.partial" -Algorithm SHA256).Hash -ne $digest) { throw "Checksum mismatch in $path.partial" }
            Move-Item -LiteralPath "$path.partial" -Destination $path
        } elseif ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $digest) {
            throw "Checksum mismatch in $path"
        }
        Write-Output "Verified $name"
    }
    Write-Output 'MODEL OK'
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
