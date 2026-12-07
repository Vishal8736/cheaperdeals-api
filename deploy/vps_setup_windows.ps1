# v24.21: runs ON a Windows VPS/server (uploaded + executed by the app's own "Host on your VPS" page,
# api/app/services/vpscli.py). Same spirit as run_local.bat/scripts/local_run.py on a Windows desktop -
# install Python if missing, make a venv, install requirements - plus the one thing a server (and not a desktop
# someone is sitting at) needs: a Task Scheduler task so it restarts the app on every boot, with no one logged in.
#
# You can also just read this file and run it yourself by hand (as Administrator); it does not have to come
# from the app's UI.
param(
    [Parameter(Mandatory=$true)][string]$AppDir,
    [Parameter(Mandatory=$true)][string]$ZipPath,
    [Parameter(Mandatory=$true)][string]$EnvPath,
    [Parameter(Mandatory=$true)][int]$Port
)
$ErrorActionPreference = "Stop"
$TaskName = "AIOAutonomousBusiness"

function Say($msg) { Write-Host ">> $msg" }
function Die($msg) { Write-Host "FAIL: $msg"; exit 1 }

Say "Step 1/6: Python check"
$py = $null
foreach ($cand in @("python", "py")) {
    if (Get-Command $cand -ErrorAction SilentlyContinue) { $py = $cand; break }
}
if (-not $py) {
    Say "Python nahi mila - winget se install karne ki koshish..."
    try {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements | Out-Null
        }
    } catch { Say "winget se nahi hua, python.org installer try karenge..." }
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Say "python.org se silent installer download kar rahe hain..."
        $installer = Join-Path $env:TEMP "python-installer.exe"
        try {
            Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe" -OutFile $installer -UseBasicParsing
            Start-Process -FilePath $installer -ArgumentList "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0" -Wait
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        } catch { Die "Python install nahi ho paya (winget bhi fail, direct download bhi fail): $_" }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) { $py = "python" }
    else { Die "Python install ke baad bhi PATH mein nahi mil raha - server restart karke dubara try karo." }
}
Say "Mila: $(& $py --version 2>&1)"

Say "Step 2/6: Unpacking code into $AppDir"
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
try {
    Expand-Archive -Path $ZipPath -DestinationPath $AppDir -Force
} catch { Die "Unzip fail ho gaya: $_" }
if (-not (Test-Path (Join-Path $AppDir "api\app\main.py"))) { Die "Unzip ke baad api\app\main.py nahi mila - zip corrupt ho sakta hai" }

Say "Step 3/6: Writing .env"
Copy-Item -Path $EnvPath -Destination (Join-Path $AppDir "api\.env") -Force

Say "Step 4/6: Virtual environment + packages (pehli baar 1-3 minute lag sakte hain)"
$venvDir = Join-Path $AppDir "venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $py -m venv $venvDir
    if (-not (Test-Path $venvPy)) { Die "Virtual environment nahi ban paya" }
}
& $venvPy -m pip install --disable-pip-version-check -q --upgrade pip
& $venvPy -m pip install --disable-pip-version-check -q -r (Join-Path $AppDir "api\requirements.txt")
if ($LASTEXITCODE -ne 0) { Die "pip install fail ho gaya - internet check karo" }

Say "Step 5/6: Startup task bana rahe hain (Task Scheduler)"
$wrapperPath = Join-Path $AppDir "run_service.bat"
$wrapperContent = "@echo off`r`ncd /d `"$AppDir\api`"`r`n`"$venvDir\Scripts\uvicorn.exe`" app.main:app --host 0.0.0.0 --port $Port --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips=*`r`n"
Set-Content -Path $wrapperPath -Value $wrapperContent -Encoding ASCII

schtasks /Query /TN $TaskName 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { schtasks /Delete /TN $TaskName /F | Out-Null }
schtasks /Create /TN $TaskName /SC ONSTART /RU SYSTEM /RL HIGHEST /TR "`"$wrapperPath`"" /F | Out-Null
if ($LASTEXITCODE -ne 0) { Die "Task Scheduler entry nahi ban paya" }
schtasks /Run /TN $TaskName | Out-Null

Say "Step 6/6: Health check"
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 1500
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 3
        if ($resp.StatusCode -eq 200) { $ok = $true; break }
    } catch {}
}
if ($ok) {
    Say "Service chal rahi hai aur /health theek jawab de raha hai."
    Write-Output "AIO_SETUP_OK"
    exit 0
} else {
    Say "Task bana aur chalaya gaya par 20 second mein healthy nahi hua. Task Scheduler mein '$TaskName' ka history/last-run check karo."
    exit 1
}
