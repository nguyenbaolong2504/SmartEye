$ErrorActionPreference = 'Stop'
$projectPath = 'C:\SmartEye'

try {
    if (-not (Test-Path -LiteralPath (Join-Path $projectPath 'docker-compose.yml'))) {
        if (Test-Path -LiteralPath (Join-Path $projectPath 'compose.yml')) {
            $composeFile = 'compose.yml'
        } else {
            throw "Khong tim thay du an SmartEye tai $projectPath."
        }
    } else {
        $composeFile = 'docker-compose.yml'
    }

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'May chua tim thay Docker. Hay cai/mo Docker Desktop va doi Engine chay roi bam file nay lan nua.'
    }

    Set-Location -LiteralPath $projectPath
    $port = 8080
    $envFile = Join-Path $projectPath '.env'
    if (Test-Path -LiteralPath $envFile) {
        $portLine = Select-String -LiteralPath $envFile -Pattern '^\s*FRONTEND_PORT\s*=\s*([^#\s]+)' | Select-Object -First 1
        if ($portLine -and $portLine.Matches[0].Groups[1].Value -match '^\d+$') {
            $port = [int]$portLine.Matches[0].Groups[1].Value
        }
    }

    Write-Host 'Dang khoi dong SmartEye. Lan dau co the mat vai phut...' -ForegroundColor Cyan
    docker compose up -d --build --wait --wait-timeout 240
    if ($LASTEXITCODE -ne 0) {
        throw 'Docker Compose khong khoi dong thanh cong. Kiem tra Docker Desktop va loi phia tren.'
    }

    $url = "http://localhost:$port"
    Write-Host "SmartEye da san sang: $url" -ForegroundColor Green
    Start-Process $url
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
