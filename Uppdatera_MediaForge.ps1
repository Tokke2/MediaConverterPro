# MediaForge independent recovery updater for Windows PowerShell 5.1+.
# No Python or app dependencies. Start via Uppdatera_MediaForge.vbs.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = [IO.Path]::GetFullPath($PSScriptRoot)
$api = 'https://api.github.com/repos/Tokke2/MediaConverterPro/releases/latest'
$repo = 'https://github.com/Tokke2/MediaConverterPro.git'
$allowed = @('.gitignore', 'AGENTS.md', 'LICENSE', 'README.md', 'README_fotoverktyg.md', 'SUPPORT.md',
    'Starta_Fotoverktyg.ps1', 'Starta_Fotoverktyg.vbs', 'Uppdatera_Release.ps1',
    'Uppdatera_MediaForge.ps1', 'Uppdatera_MediaForge.vbs', 'fotoverktyg.pyw',
    'fotoverktyg_icon.ico', 'fotoverktyg_icon.png', 'fotoverktyg_icon.svg',
    'mediaforge_logo.svg', 'mediaforge_logo_print.svg', 'start_mediaforge.sh', 'update_release.sh')

function Message([string]$text, [string]$kind = 'Information') {
    [void][Windows.Forms.MessageBox]::Show($text, 'MediaForge - uppdatering', 'OK', $kind)
}
function Git([string[]]$arguments, [int[]]$acceptable = @(0)) {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & git.exe -C $root @arguments 2>&1
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $oldPreference }
    if ($code -notin $acceptable) { throw "Git misslyckades ($($arguments[0])): $($output -join ' ')" }
    return [pscustomobject]@{ Code = $code; Text = ($output -join "`n").Trim() }
}
function EnsureAppClosed {
    # Do not stop processes or interrupt an active job. Query failures are fatal.
    $app = [IO.Path]::Combine($root, 'fotoverktyg.pyw')
    $running = Get-CimInstance Win32_Process -Filter "name = 'pythonw.exe' or name = 'python.exe'" -ErrorAction Stop |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($app, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
    if ($running) { throw 'MediaForge verkar fortfarande vara igång. Avsluta appen via systemfältet och försök igen.' }
}
function Hash([string]$path) { (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
function CheckLink([string]$path) {
    if (Test-Path -LiteralPath $path) {
        $item = Get-Item -LiteralPath $path -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Symboliska länkar ersätts inte: $path" }
        if ($item.PSIsContainer) { throw "Förväntade en fil: $path" }
    }
}
function UpdateGit([string]$tag) {
    if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) { throw 'Git saknas. Installera Git för att uppdatera denna Git-arbetskopia.' }
    $top = (Git @('rev-parse', '--show-toplevel')).Text
    if ([IO.Path]::GetFullPath($top).TrimEnd('\') -ine $root.TrimEnd('\')) { throw 'Git-arbetskopians rot är inte programmappen.' }
    $origin = (Git @('remote', 'get-url', 'origin')).Text.TrimEnd('/')
    if ($origin -notin @($repo, 'https://github.com/Tokke2/MediaConverterPro', 'git@github.com:Tokke2/MediaConverterPro.git', 'git@github.com:Tokke2/MediaConverterPro')) { throw 'Git-arbetskopian har fel origin och uppdateras inte.' }
    $branch = (Git @('symbolic-ref', '--short', 'HEAD')).Text
    if ($branch -in @('main', 'master') -or -not $branch) { throw 'Git-uppdatering är spärrad på main, master och frikopplad HEAD.' }
    if ((Git @('status', '--porcelain', '--untracked-files=all')).Text) { throw 'Git-arbetskopian har lokala ändringar. Spara dem innan uppdatering; inget har ändrats.' }
    $local = (Git @('rev-parse', 'HEAD')).Text
    [void](Git @('check-ref-format', "refs/tags/$tag"))
    [void](Git @('fetch', '--quiet', '--no-tags', $repo, "refs/tags/$tag"))
    $remote = (Git @('rev-parse', 'FETCH_HEAD')).Text
    if ($local -eq $remote) { return $false }
    if ((Git @('merge-base', '--is-ancestor', $remote, $local) @(0, 1)).Code -eq 0) { return $false }
    if ((Git @('merge-base', '--is-ancestor', $local, $remote) @(0, 1)).Code -ne 0) { throw 'Releasen kan inte snabbspolas säkert på aktuell gren.' }
    [void](Git @('fetch', '--quiet', '--no-tags', $repo, "refs/heads/$branch"))
    if ((Git @('merge-base', '--is-ancestor', $remote, 'FETCH_HEAD') @(0, 1)).Code -ne 0) { throw 'Releasen finns inte på motsvarande ursprungsgren.' }
    if ((Git @('status', '--porcelain', '--untracked-files=all')).Text -or (Git @('rev-parse', 'HEAD')).Text -ne $local -or (Git @('symbolic-ref', '--short', 'HEAD')).Text -ne $branch) { throw 'Arbetskopian ändrades under kontrollen; ingen uppdatering gjordes.' }
    $diffArgs = @('diff', '--quiet', $local, $remote, '--') + $allowed
    if ((Git $diffArgs @(0, 1)).Code -eq 0) { return $false }
    EnsureAppClosed
    [void](Git @('reset', '--keep', $remote))
    if ((Git @('rev-parse', 'HEAD')).Text -ne $remote -or (Git @('status', '--porcelain', '--untracked-files=all')).Text) { throw 'Git kunde inte verifiera uppdateringen. Kontrollera arbetskopian manuellt.' }
    return $true
}
function DownloadLimited([string]$url, [string]$target) {
    $request = [Net.HttpWebRequest]::Create($url)
    $request.UserAgent = 'MediaForge-Recovery-Updater'
    $request.Timeout = 60000
    $request.ReadWriteTimeout = 60000
    $response = $request.GetResponse()
    try {
        if ($response.ContentLength -gt 83886080) { throw 'Releasearkivet är för stort.' }
        $inputStream = $response.GetResponseStream()
        $outputStream = [IO.File]::Create($target)
        try {
            $buffer = New-Object byte[] 65536
            [long]$total = 0
            while (($count = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $total += $count
                if ($total -gt 83886080) { throw 'Releasearkivet är för stort.' }
                $outputStream.Write($buffer, 0, $count)
            }
        } finally { $outputStream.Dispose(); $inputStream.Dispose() }
    } finally { $response.Dispose() }
}
function UpdateArchive([string]$tag, [string]$work) {
    $archive = Join-Path $work 'release.zip'
    $stage = Join-Path $work 'stage'
    $backup = Join-Path $work 'backup'
    [void](New-Item -ItemType Directory -Path $stage, $backup)
    DownloadLimited ('https://codeload.github.com/Tokke2/MediaConverterPro/zip/refs/tags/' + [Uri]::EscapeDataString($tag)) $archive
    $zip = [IO.Compression.ZipFile]::OpenRead($archive)
    $entries = @{}
    $roots = @{}
    [long]$total = 0
    try {
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName
            if ($name.Contains('\') -or $name.StartsWith('/') -or $name -match '(^|/)\.\.(/|$)') { throw 'Releasearkivet innehåller en osäker sökväg.' }
            $parts = $name.Split('/')
            if ($parts[0]) { $roots[$parts[0]] = $true }
            if ($parts.Count -ne 2 -or $parts[1] -notin $allowed -or -not $parts[1]) { continue }
            if ($entries.ContainsKey($parts[1])) { throw "Dubblerad fil i releasearkivet: $($parts[1])" }
            if ((($entry.ExternalAttributes -shr 16) -band 0xF000) -eq 0xA000) { throw 'Symbolisk länk i releasearkivet.' }
            if ($entry.Length -gt 41943040) { throw 'En releasefil är för stor.' }
            $total += $entry.Length
            if ($total -gt 104857600) { throw 'Releasefilerna är för stora.' }
            $staged = Join-Path $stage $parts[1]
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $staged)
            if ((Get-Item -LiteralPath $staged).Length -ne $entry.Length) { throw 'En releasefil är ofullständig.' }
            $entries[$parts[1]] = $staged
        }
    } finally { $zip.Dispose() }
    if ($roots.Count -ne 1 -or -not $entries.ContainsKey('fotoverktyg.pyw')) { throw 'Releasearkivet saknar programmets filer eller har fel struktur.' }
    $changed = @()
    $originalHashes = @{}
    foreach ($name in $entries.Keys) {
        $destination = Join-Path $root $name
        CheckLink $destination
        $oldHash = if (Test-Path -LiteralPath $destination) { Hash $destination } else { $null }
        if ($oldHash -ne (Hash $entries[$name])) { $changed += $name; $originalHashes[$name] = $oldHash }
    }
    if (-not $changed.Count) { return $false }
    $fileList = ($changed | Sort-Object) -join "`n"
    $confirmation = [Windows.Forms.MessageBox]::Show("Följande programfiler kommer att ersättas:`n`n$fileList`n`nFortsätta?", 'MediaForge - uppdatering', 'YesNo', 'Question')
    if ($confirmation -ne [Windows.Forms.DialogResult]::Yes) { throw 'Uppdateringen avbröts. Inga filer ändrades.' }
    foreach ($name in $changed) {
        $destination = Join-Path $root $name
        CheckLink $destination
        if ($null -ne $originalHashes[$name]) {
            Copy-Item -LiteralPath $destination -Destination (Join-Path $backup $name)
            if ((Hash (Join-Path $backup $name)) -ne $originalHashes[$name]) { throw "Filen ändrades under säkerhetskopieringen: $name" }
        } elseif (Test-Path -LiteralPath $destination) { throw "Filen skapades under uppdateringen: $name" }
    }
    EnsureAppClosed
    $replaced = New-Object 'System.Collections.Generic.List[string]'
    try {
        foreach ($name in $changed) {
            $destination = Join-Path $root $name
            CheckLink $destination
            if ($null -ne $originalHashes[$name]) {
                if (-not (Test-Path -LiteralPath $destination) -or (Hash $destination) -ne $originalHashes[$name]) { throw "Filen ändrades under uppdateringen: $name" }
            } elseif (Test-Path -LiteralPath $destination) { throw "Filen skapades under uppdateringen: $name" }
            # Stage and target must be on the same volume for File.Replace.
            $temporary = Join-Path $root ('.mediaforge-update-' + [Guid]::NewGuid().ToString('N'))
            try {
                Copy-Item -LiteralPath $entries[$name] -Destination $temporary
                if (Test-Path -LiteralPath $destination) { [IO.File]::Replace($temporary, $destination, $null) }
                else { [IO.File]::Move($temporary, $destination) }
            } finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
            $replaced.Add($name)
        }
        foreach ($name in $changed) {
            if ((Hash (Join-Path $root $name)) -ne (Hash $entries[$name])) { throw "Verifiering misslyckades: $name" }
        }
    } catch {
        $originalError = $_
        $failed = @()
        foreach ($name in $replaced) {
            try {
                $destination = Join-Path $root $name
                $saved = Join-Path $backup $name
                if ((Test-Path -LiteralPath $destination) -and (Hash $destination) -ne (Hash $entries[$name])) { throw 'Filen ändrades efter installationen; den lämnas orörd.' }
                if (Test-Path -LiteralPath $saved) { Copy-Item -LiteralPath $saved -Destination $destination -Force }
                elseif (Test-Path -LiteralPath $destination) { Remove-Item -LiteralPath $destination -Force }
            } catch { $failed += $name }
        }
        throw "Uppdateringen misslyckades: $originalError`nÅterställning misslyckades för: $($failed -join ', '). Säkerhetskopia: $backup"
    }
    return $true
}

$work = $null
$completed = $false
$lock = $null
try {
    if (-not (Test-Path -LiteralPath (Join-Path $root 'fotoverktyg.pyw')) -and -not (Test-Path -LiteralPath (Join-Path $root 'Starta_Fotoverktyg.vbs'))) { throw 'Lägg uppdateringsfilerna i samma mapp som MediaForge.' }
    $answer = [Windows.Forms.MessageBox]::Show('Avsluta MediaForge och pågående jobb innan du fortsätter. Programfiler med ändringar ersätts av senaste releasen; inställningar, loggar och användardata behålls. Uppdatera nu?', 'MediaForge - uppdatering', 'YesNo', 'Question')
    if ($answer -ne [Windows.Forms.DialogResult]::Yes) { exit 0 }
    EnsureAppClosed
    $lockName = [Convert]::ToBase64String([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace('/', '_').Replace('+', '-').TrimEnd('=')
    $lockPath = Join-Path ([IO.Path]::GetTempPath()) ("MediaForge-update-$lockName.lock")
    $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $release = Invoke-RestMethod -Uri $api -Headers @{ 'User-Agent' = 'MediaForge-Recovery-Updater'; 'Accept' = 'application/vnd.github+json' } -TimeoutSec 30
    $tag = [string]$release.tag_name
    if ($tag -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$') { throw 'Releasen har en ogiltig tagg.' }
    $work = Join-Path ([IO.Path]::GetTempPath()) ('MediaForge-recovery-' + [Guid]::NewGuid().ToString('N'))
    [void](New-Item -ItemType Directory -Path $work)
    EnsureAppClosed
    if (Test-Path -LiteralPath (Join-Path $root '.git')) { $changed = UpdateGit $tag }
    else { $changed = UpdateArchive $tag $work }
    $completed = $true
    if ($changed) { Message "MediaForge uppdaterades till release $tag. Appen startas nu minimerad." }
    else { Message "Appfilerna är redan aktuella för release $tag. Appen startas nu minimerad." }
    $launcher = Join-Path $root 'Starta_Fotoverktyg.vbs'
    if (-not (Test-Path -LiteralPath $launcher)) { throw 'Uppdateringen är klar, men startfilen Starta_Fotoverktyg.vbs saknas.' }
    Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $launcher + '"') -WorkingDirectory $root -WindowStyle Hidden
} catch {
    $detail = $_.Exception.Message
    if ($work -and -not $completed -and (Test-Path -LiteralPath (Join-Path $work 'backup'))) { $detail += "`n`nEventuell säkerhetskopia finns i: $work" }
    Message ("Uppdateringen kunde inte slutföras.`n`n" + $detail) 'Error'
    exit 1
} finally {
    if ($lock) { $lock.Dispose() }
    if ($work -and $completed -and (Test-Path -LiteralPath $work)) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
}
