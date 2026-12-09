# Deepsiki OCR worker: Windows built-in OCR (Windows.Media.Ocr), no extra packages.
# Started once by app.py and kept alive. Protocol (UTF-8, one request per line on stdin):
#   in : absolute path of an image file
#   out: one line per recognized text line as "x<TAB>y<TAB>w<TAB>h<TAB>text", then "<<END>>"
#        (or "<<ERR>> message" then "<<END>>" on failure)
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]

$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, [Type]$t) {
    $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
    $null = $task.Wait(-1)
    $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("ko"))
if ($null -eq $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
"<<READY>>"
[Console]::Out.Flush()

while ($null -ne ($path = [Console]::In.ReadLine())) {
    try {
        # Read the bytes up front so no handle stays open on the file: the overlay overwrites
        # the same capture file on every screen look.
        $bytes = [System.IO.File]::ReadAllBytes($path.Trim())
        $memory = New-Object System.IO.MemoryStream(, $bytes)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
        try {
            $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            foreach ($line in $result.Lines) {
                $x1 = [double]::MaxValue; $y1 = [double]::MaxValue; $x2 = 0.0; $y2 = 0.0
                foreach ($w in $line.Words) {
                    $r = $w.BoundingRect
                    if ($r.X -lt $x1) { $x1 = $r.X }
                    if ($r.Y -lt $y1) { $y1 = $r.Y }
                    if ($r.X + $r.Width -gt $x2) { $x2 = $r.X + $r.Width }
                    if ($r.Y + $r.Height -gt $y2) { $y2 = $r.Y + $r.Height }
                }
                $text = ($line.Text -replace "[`t`r`n]", " ")
                "{0}`t{1}`t{2}`t{3}`t{4}" -f [int]$x1, [int]$y1, [int]($x2 - $x1), [int]($y2 - $y1), $text
            }
            $bitmap.Dispose()
        } finally {
            $stream.Dispose()
            $memory.Dispose()
        }
    } catch {
        "<<ERR>> " + ($_.Exception.Message -replace "[`r`n]", " ")
    }
    "<<END>>"
    [Console]::Out.Flush()
}
