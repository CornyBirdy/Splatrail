<#
Osmo 360 equirectangular video -> pinhole JPEG views for RealityScan / LichtFeld Studio.
Images only, no poses. Output goes to <clip name>_splat\images (and \masks with -Mask).
#>
param(
  [string]$Video,
  [double]$Interval = 0.75,   # seconds between sampled frames (0.5-1 recommended)
  [int]$Views = 6,            # pinhole views per frame (6-8)
  [double]$Fov = 90,          # field of view per view, degrees (90 gives overlap)
  [double]$Pitch = 0,         # tilt views up (+) / down (-). +15 pushes a selfie pole out of frame
  [int]$Size = 1600,          # square view size in pixels
  [int]$Quality = 3,          # JPEG quality 2 (best) .. 6 (smallest)
  [string]$DropViews = "",    # comma list of view indexes to skip, e.g. "3" (view 0 faces yaw 0)
  [switch]$Mask,              # also write masks hiding the operator + pole
  [double]$OperatorYaw = 180, # where the operator sits in the equirect (deg, 0 = centre of frame)
  [double]$OperatorWidth = 70,# horizontal width of operator mask, degrees
  [double]$NadirDeg = 40,     # mask everything below this many degrees under the horizon
  [string]$Out = ""
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
if (-not $Video) {
  $d = New-Object System.Windows.Forms.OpenFileDialog
  $d.Title = "Pick the Osmo 360 equirectangular video"
  $d.Filter = "Video|*.mp4;*.mov;*.mkv|All|*.*"
  if ($d.ShowDialog() -ne "OK") { exit 1 }
  $Video = $d.FileName
}
if (-not (Test-Path $Video)) { throw "File not found: $Video" }
if ($Views -lt 3 -or $Views -gt 12) { throw "-Views must be 3..12" }
if (-not $Out) { $Out = Join-Path (Split-Path -Parent (Resolve-Path $Video)) ((Get-Item $Video).BaseName + "_splat") }
$img = Join-Path $Out "images"
New-Item -ItemType Directory -Force -Path $img | Out-Null
$drop = @($DropViews -split "," | Where-Object { $_ -ne "" } | ForEach-Object { [int]$_ })
$keep = @(0..($Views-1) | Where-Object { $drop -notcontains $_ })
if ($keep.Count -eq 0) { throw "All views dropped" }
$step = 360.0 / $Views
$fps = 1.0 / $Interval
$inv = [Globalization.CultureInfo]::InvariantCulture
function F($x) { ([double]$x).ToString("0.###", $inv) }

# One decode, N crops: split -> v360 per view -> one JPEG sequence per view.
$n = $keep.Count
$fc = "[0:v]fps=$(F $fps),split=$n" + (($keep | ForEach-Object { "[s$_]" }) -join "") + ";"
$args2 = @("-hide_banner","-loglevel","error","-stats","-y","-i",$Video)
$maps = @()
foreach ($i in $keep) {
  $yaw = F (($i * $step + 180) % 360 - 180)
  $fc += "[s$i]v360=e:flat:yaw=${yaw}:pitch=$(F $Pitch):h_fov=$(F $Fov):v_fov=$(F $Fov):w=${Size}:h=${Size}:interp=cubic[v$i];"
  $maps += @("-map","[v$i]","-q:v","$Quality","-start_number","1",(Join-Path $img "f%05d_v$i.jpg"))
}
$fc = $fc.TrimEnd(";")
Write-Host "Extracting $n views every $Interval s from $Video ..."
& ffmpeg @args2 -filter_complex $fc @maps
if ($LASTEXITCODE -ne 0) { throw "ffmpeg failed" }

if ($Mask) {
  $md = Join-Path $Out "masks"
  New-Item -ItemType Directory -Force -Path $md | Out-Null
  # Equirect mask: white = keep, black = operator sector + nadir (pole) band.
  $cx = "(iw/2+($(F $OperatorYaw))/360*iw)"; $hw = "($(F $OperatorWidth)/360*iw/2)"
  $ny = "(ih*(90+$(F $NadirDeg))/180)"
  $mf = "color=white:s=1920x960,format=gray,drawbox=x=$cx-$hw`:y=0:w=2*$hw`:h=ih:color=black:t=fill," +
        "drawbox=x=$cx-$hw-iw`:y=0:w=2*$hw`:h=ih:color=black:t=fill," +
        "drawbox=x=$cx-$hw+iw`:y=0:w=2*$hw`:h=ih:color=black:t=fill," +
        "drawbox=x=0:y=$ny`:w=iw:h=ih:color=black:t=fill,split=$n" + (($keep | ForEach-Object { "[m$_]" }) -join "") + ";"
  foreach ($i in $keep) {
    $yaw = F (($i * $step + 180) % 360 - 180)
    $mf += "[m$i]v360=e:flat:yaw=${yaw}:pitch=$(F $Pitch):h_fov=$(F $Fov):v_fov=$(F $Fov):w=${Size}:h=${Size}:interp=near,lutyuv=y='if(gt(val,128),255,0)'[o$i];"
  }
  $mf = $mf.TrimEnd(";")
  $mm = @(); foreach ($i in $keep) { $mm += @("-map","[o$i]","-frames:v","1",(Join-Path $md "mask_v$i.png")) }
  & ffmpeg -hide_banner -loglevel error -y -filter_complex $mf @mm
  if ($LASTEXITCODE -ne 0) { throw "mask generation failed" }
  # One mask per image, named after the image (<image>.png), tiny files.
  Get-ChildItem $img -Filter *.jpg | ForEach-Object {
    $v = ($_.BaseName -split "_")[-1]
    Copy-Item (Join-Path $md "mask_$v.png") (Join-Path $md ($_.BaseName + ".png"))
  }
  Get-ChildItem $md -Filter "mask_v*.png" | Remove-Item
}
$cnt = (Get-ChildItem $img -Filter *.jpg).Count
$mb = [math]::Round(((Get-ChildItem $img -Filter *.jpg | Measure-Object Length -Sum).Sum)/1MB,1)
Write-Host "`nDone: $cnt images, $mb MB -> $Out"
Start-Process explorer.exe $Out
