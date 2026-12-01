$ErrorActionPreference = 'Stop'
$projectPath = $PSScriptRoot
Set-Location -LiteralPath $projectPath
$dataPath = Join-Path $projectPath 'backend\data'

function Listening($port) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}
function Wait-Http($url) {
    for ($attempt=0; $attempt -lt 30; $attempt++) {
        try { $null=Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 2; return } catch { Start-Sleep -Seconds 1 }
    }
    throw "Dich vu chua san sang: $url. Xem log trong backend\data."
}
try {
    if (-not (Listening 27017)) {
        $mongo=Get-ChildItem (Join-Path $dataPath 'tools') -Filter mongod.exe -Recurse | Select-Object -First 1
        if (-not $mongo) { throw 'Khong tim thay MongoDB trong backend\data\tools.' }
        $dbPath=Join-Path $dataPath 'mongo-local'
        New-Item -ItemType Directory -Force -Path $dbPath | Out-Null
        Start-Process $mongo.FullName -ArgumentList "--bind_ip 127.0.0.1 --port 27017 --dbpath `"$dbPath`"" -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataPath 'local-mongo.log') -RedirectStandardError (Join-Path $dataPath 'local-mongo.err.log')
        for ($i=0; $i -lt 30 -and -not (Listening 27017); $i++) { Start-Sleep -Seconds 1 }
        if (-not (Listening 27017)) { throw 'MongoDB chua khoi dong duoc.' }
    }
    if (-not (Listening 8000)) {
        Start-Process (Join-Path $projectPath '.venv\Scripts\python.exe') -ArgumentList '-m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000' -WorkingDirectory $projectPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataPath 'local-api.log') -RedirectStandardError (Join-Path $dataPath 'local-api.err.log')
    }
    Wait-Http 'http://127.0.0.1:8000/api/health'
    if (-not (Listening 5173)) {
        $node=(Get-Command node.exe -ErrorAction Stop).Source
        $vite=Join-Path $projectPath 'node_modules\vite\bin\vite.js'
        Start-Process $node -ArgumentList "`"$vite`" --host 127.0.0.1 --port 5173 --strictPort" -WorkingDirectory $projectPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataPath 'local-web.log') -RedirectStandardError (Join-Path $dataPath 'local-web.err.log')
    }
    Wait-Http 'http://127.0.0.1:5173/api/health'
    Start-Process 'http://127.0.0.1:5173/'
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    Read-Host 'Nhan Enter de dong'
    exit 1
}
