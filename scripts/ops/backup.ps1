<#
.SYNOPSIS
ResumeFlow 自动备份脚本（Windows PowerShell 5.1+）

.DESCRIPTION
备份 MySQL 全库（gzip 压缩）、ai-service/.pi-agent 配置目录（与 Linux restore.sh 互通的 tar.gz）
及（可选）MinIO 数据卷，生成无 BOM UTF-8 的 SHA256SUMS 校验文件并自动清理过期备份。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\ops\backup.ps1
powershell -ExecutionPolicy Bypass -File scripts\ops\backup.ps1 -SkipMinio -KeepDays 30
#>
param(
    [string]$OutRoot = "",
    [int]$KeepDays = 14,
    [switch]$SkipMinio
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $OutRoot) {
    $OutRoot = Join-Path $RepoRoot "backups"
}

# 读取根目录 .env 作为默认配置（不覆盖已有环境变量，自动剥离首尾成对引号）
$EnvFile = Join-Path $RepoRoot ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile -Encoding UTF8 | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { return }
        $idx = $line.IndexOf("=")
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim()
        if ($k -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { return }
        if ($v.Length -ge 2) {
            if (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'"))) {
                $v = $v.Substring(1, $v.Length - 2)
            }
        }
        if (-not [Environment]::GetEnvironmentVariable($k)) {
            [Environment]::SetEnvironmentVariable($k, $v, "Process")
        }
    }
}

$MysqlContainer = if ($env:MYSQL_CONTAINER) { $env:MYSQL_CONTAINER } else { "vitaflow-mysql" }
$MinioContainer = if ($env:MINIO_CONTAINER) { $env:MINIO_CONTAINER } else { "vitaflow-minio" }
$MysqlDb = if ($env:MYSQL_DATABASE) { $env:MYSQL_DATABASE } else { "vitaflow" }
$MysqlPwd = if ($env:MYSQL_ROOT_PASSWORD) { $env:MYSQL_ROOT_PASSWORD } else { "123456" }

if ($MysqlDb -notmatch '^[A-Za-z0-9_]+$') {
    throw "非法数据库名：$MysqlDb"
}

$Timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$FinalName = "vitaflow-$Timestamp"
$TargetDir = Join-Path $OutRoot $FinalName
$TempDir = "$TargetDir.tmp.$([guid]::NewGuid().ToString('N').Substring(0, 8))"
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null

$BackupSucceeded = $false
try {
    Write-Host "[backup] 开始备份至 $TargetDir"

    # 1. MySQL 全库导出并压缩：
    #    - 密码与库名通过 -e 注入容器环境变量，禁止拼进命令行字符串（防单引号破坏/注入/进程列表泄露）；
    #    - 先 mysqldump 落临时文件再 && gzip，避免 /bin/sh 管道吞掉 mysqldump 失败码产出空包。
    Write-Host "[backup] 1/3 导出 MySQL ($MysqlDb)..."
    $MysqlDumpPath = Join-Path $TempDir "mysql.sql.gz"
    $RunTag = [guid]::NewGuid().ToString("N").Substring(0, 12)
    $ContainerSql = "/tmp/vitaflow-backup-$RunTag.sql"
    $ContainerGz = "$ContainerSql.gz"
    try {
        docker exec `
            -e "MYSQL_PWD=$MysqlPwd" `
            -e "TARGET_DB=$MysqlDb" `
            -e "TMP_SQL=$ContainerSql" `
            $MysqlContainer `
            sh -c 'mysqldump -uroot --single-transaction --quick --routines --triggers --default-character-set=utf8mb4 "$TARGET_DB" > "$TMP_SQL" && gzip -9 "$TMP_SQL"'
        if ($LASTEXITCODE -ne 0) { throw "MySQL 导出或压缩失败（exit=$LASTEXITCODE）" }

        docker cp "${MysqlContainer}:${ContainerGz}" $MysqlDumpPath
        if ($LASTEXITCODE -ne 0) { throw "从容器复制 mysql.sql.gz 失败（exit=$LASTEXITCODE）" }
    } finally {
        docker exec $MysqlContainer rm -f $ContainerSql $ContainerGz *> $null
    }

    $DumpInfo = Get-Item $MysqlDumpPath
    if ($DumpInfo.Length -le 32) {
        throw "mysql.sql.gz 异常过小（$($DumpInfo.Length) 字节），已中止备份"
    }

    # 2. ai-service/.pi-agent 配置目录（优先 tar.gz，与 Linux restore.sh 完全互通）
    $PiAgentDir = Join-Path $RepoRoot "ai-service\.pi-agent"
    if (Test-Path $PiAgentDir) {
        Write-Host "[backup] 2/3 打包 ai-service/.pi-agent..."
        $TarCmd = Get-Command tar -ErrorAction SilentlyContinue
        if ($TarCmd) {
            & tar -czf (Join-Path $TempDir "pi-agent.tar.gz") -C (Join-Path $RepoRoot "ai-service") .pi-agent
            if ($LASTEXITCODE -ne 0) { throw "打包 .pi-agent 失败（exit=$LASTEXITCODE）" }
        } else {
            Compress-Archive -Path $PiAgentDir -DestinationPath (Join-Path $TempDir "pi-agent.zip") -Force
        }
    } else {
        Write-Host "[backup] 2/3 跳过 ai-service/.pi-agent（目录不存在）"
    }

    # 3. MinIO 数据卷
    if (-not $SkipMinio) {
        docker inspect $MinioContainer *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[backup] 3/3 打包 MinIO /data..."
            docker run --rm --volumes-from "${MinioContainer}:ro" -v "${TempDir}:/backup" alpine:3.20 tar -czf /backup/minio-data.tar.gz -C /data .
            if ($LASTEXITCODE -ne 0) { throw "MinIO 备份失败（exit=$LASTEXITCODE）" }
        } else {
            Write-Host "[backup] 3/3 跳过 MinIO（容器 $MinioContainer 不存在）"
        }
    } else {
        Write-Host "[backup] 3/3 已按 -SkipMinio 跳过 MinIO"
    }

    # 写入无 BOM UTF-8 + LF 的 SHA256SUMS，确保在 Linux sha256sum -c 下直接通过
    $HashLines = @(Get-ChildItem -Path $TempDir -File | Sort-Object Name | ForEach-Object {
        $hash = (Get-FileHash -Path $_.FullName -Algorithm SHA256).Hash.ToLower()
        "$hash  $($_.Name)"
    })
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $TempDir "SHA256SUMS"), (($HashLines -join "`n") + "`n"), $Utf8NoBom)

    # 全部步骤成功后原子重命名为正式备份目录
    Rename-Item -Path $TempDir -NewName $FinalName
    $BackupSucceeded = $true
} finally {
    if (-not $BackupSucceeded -and (Test-Path $TempDir)) {
        Remove-Item -Recurse -Force $TempDir -ErrorAction SilentlyContinue
    }
}

# 滚动清理过期正式备份目录
if ($KeepDays -gt 0) {
    $Cutoff = (Get-Date).AddDays(-$KeepDays)
    Get-ChildItem -Path $OutRoot -Directory -Filter "vitaflow-*" |
        Where-Object { $_.Name -notlike "*.tmp.*" -and $_.LastWriteTime -lt $Cutoff } |
        Remove-Item -Recurse -Force
}

Write-Host "[backup] 备份完成：$TargetDir"
Get-ChildItem -Path $TargetDir | Format-Table Name, Length, LastWriteTime
