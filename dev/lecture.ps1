# PowerShell 7, desktop SAPI and the project's Windows FFmpeg. Local QA only.
param(
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$Tools = "$env:LOCALAPPDATA\LectureDub-ZH\Runtime\.tools\bin",
    [string]$Speaker = 'Microsoft Zira Desktop'
)

$ErrorActionPreference = 'Stop'
$cases = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'lecture.json') -Raw | ConvertFrom-Json
$voice = New-Object -ComObject SAPI.SpVoice
$token = $voice.GetVoices() | Where-Object { $_.GetDescription().StartsWith($Speaker) }
if (@($token).Count -ne 1) { throw "Choose an installed English desktop voice with -Speaker." }
$voice.Voice = $token
$voice.Rate = 0
$root = (New-Item -ItemType Directory -Path $OutputDirectory).FullName
$files = @()
$inputs = @()
$graph = @()
$labels = ''
$captions = @()
$frames = 0L

function Format-LectureTime([long]$Frame) {
    [TimeSpan]::FromMilliseconds([Math]::Round($Frame / 16.0)).ToString('hh\:mm\:ss\,fff')
}

foreach ($case in $cases) {
    $n = $files.Count + 1
    $wav = Join-Path $root "$n.wav"
    $stream = New-Object -ComObject SAPI.SpFileStream
    $stream.Format.Type = 18  # SAFT16kHz16BitMono
    $stream.Open($wav, 3)
    try {
        $voice.AudioOutputStream = $stream
        $text = if ($case.speech) { $case.speech } else { $case.source }
        [void]$voice.Speak($text, 16)  # Plain text
    } finally { $stream.Close() }
    $track = (& "$Tools\ffprobe.exe" -v error -show_streams -of json $wav | ConvertFrom-Json).streams[0]
    if ($LASTEXITCODE -or $track.sample_rate -ne 16000 -or $track.time_base -ne '1/16000' -or $track.duration_ts -lt 1600) {
        throw "Unexpected speech format at $n"
    }
    $end = $frames + [long]$track.duration_ts
    $captions += "$n`n$(Format-LectureTime $frames) --> $(Format-LectureTime $end)`n$($case.source)`n"
    $gap = if ($n % 5 -eq 0) { 32000 } else { 9600 }
    $frames = $end + $gap
    $files += $wav
    $inputs += '-i', $wav
    $graph += "[$n`:a]apad=pad_len=$gap[a$n]"
    $labels += "[a$n]"
}
$graph += "$($labels)concat=n=$($files.Count):v=0:a=1[voice]"
$clip = Join-Path $root 'lecture.mp4'
& "$Tools\ffmpeg.exe" -nostdin -n -v error -f lavfi -i 'color=c=0x171b25:s=1280x720:r=25' @inputs `
    -filter_complex ($graph -join ';') -map 0:v:0 -map '[voice]' -shortest -c:v libx264 -preset veryfast `
    -g 25 -c:a aac -metadata:s:a:0 language=eng $clip
if ($LASTEXITCODE) { throw "Could not mux the local test clip." }
Set-Content -LiteralPath (Join-Path $root 'lecture.en.srt') -Encoding utf8NoBOM -Value ($captions -join "`n")
Remove-Item -LiteralPath $files
Get-FileHash -LiteralPath $clip
