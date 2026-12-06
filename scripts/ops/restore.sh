#!/usr/bin/env bash
# ResumeFlow 备份恢复脚本（Linux / macOS）
#
# 注意：恢复会覆盖当前 MySQL 数据库、.pi-agent 配置与（如有）MinIO 数据，
# 执行前请先停止 backend / ai-service（以及恢复 MinIO 时停止 minio）写入流量。
#
# 用法：
#   bash scripts/ops/restore.sh backups/vitaflow-20261206-030000 --yes
#   bash scripts/ops/restore.sh backups/vitaflow-20261206-030000 --yes --skip-minio
#   bash scripts/ops/restore.sh backups/vitaflow-20261206-030000 --yes --keep-extra-tables

set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKUP_DIR=""
CONFIRMED=0
SKIP_MINIO=0
KEEP_EXTRA_TABLES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes)
      CONFIRMED=1
      shift
      ;;
    --skip-minio)
      SKIP_MINIO=1
      shift
      ;;
    --keep-extra-tables)
      KEEP_EXTRA_TABLES=1
      shift
      ;;
    *)
      if [[ -z "${BACKUP_DIR}" ]]; then
        BACKUP_DIR="$1"
        shift
      else
        echo "未知参数：$1" >&2
        exit 2
      fi
      ;;
  esac
done

if [[ -z "${BACKUP_DIR}" || ! -d "${BACKUP_DIR}" ]]; then
  echo "用法：bash scripts/ops/restore.sh <备份目录> --yes [--skip-minio] [--keep-extra-tables]" >&2
  exit 2
fi

if [[ "${CONFIRMED}" -ne 1 ]]; then
  echo "恢复会覆盖当前数据库与文件，请确认已停写并追加 --yes 参数执行。" >&2
  exit 1
fi

BACKUP_DIR="$(cd "${BACKUP_DIR}" && pwd)"

load_dotenv_defaults() {
  local env_file="$1"
  [[ -f "${env_file}" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
    local key="${line%%=*}"
    local val="${line#*=}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [[ ${#val} -ge 2 ]]; then
      if [[ "${val:0:1}" == '"' && "${val: -1}" == '"' ]] || [[ "${val:0:1}" == "'" && "${val: -1}" == "'" ]]; then
        val="${val:1:${#val}-2}"
      fi
    fi
    if [[ -z "${!key+x}" ]]; then
      export "${key}=${val}"
    fi
  done < "${env_file}"
}

load_dotenv_defaults "${REPO_ROOT}/.env"

MYSQL_CONTAINER="${MYSQL_CONTAINER:-vitaflow-mysql}"
MINIO_CONTAINER="${MINIO_CONTAINER:-vitaflow-minio}"
MYSQL_DATABASE="${MYSQL_DATABASE:-vitaflow}"
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-123456}"

if [[ ! "${MYSQL_DATABASE}" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "非法数据库名：${MYSQL_DATABASE}" >&2
  exit 2
fi

# 1. 核验校验和
if [[ -f "${BACKUP_DIR}/SHA256SUMS" ]]; then
  echo "[restore] 校验备份文件完整性..."
  (
    cd "${BACKUP_DIR}"
    if command -v sha256sum >/dev/null 2>&1; then
      sha256sum -c SHA256SUMS
    elif command -v shasum >/dev/null 2>&1; then
      shasum -a 256 -c SHA256SUMS
    fi
  )
fi

# 2. 恢复 MySQL（默认洁净重建库，避免回滚版本时残留后来新建的表导致 Alembic 冲突）
if [[ -f "${BACKUP_DIR}/mysql.sql.gz" ]]; then
  echo "[restore] 校验 mysql.sql.gz 可读性..."
  gzip -t "${BACKUP_DIR}/mysql.sql.gz"
  echo "[restore] 恢复 MySQL (${MYSQL_DATABASE})..."
  if [[ "${KEEP_EXTRA_TABLES}" -eq 1 ]]; then
    docker exec -e MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" "${MYSQL_CONTAINER}" \
      mysql -uroot -e "CREATE DATABASE IF NOT EXISTS \`${MYSQL_DATABASE}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
  else
    docker exec -e MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" "${MYSQL_CONTAINER}" \
      mysql -uroot -e "DROP DATABASE IF EXISTS \`${MYSQL_DATABASE}\`; CREATE DATABASE \`${MYSQL_DATABASE}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
  fi
  gunzip -c "${BACKUP_DIR}/mysql.sql.gz" \
    | docker exec -i -e MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" "${MYSQL_CONTAINER}" \
      mysql -uroot --default-character-set=utf8mb4 "${MYSQL_DATABASE}"
else
  echo "[restore] 未找到 mysql.sql.gz，跳过数据库恢复"
fi

# 3. 恢复 ai-service/.pi-agent（同时兼容 Linux tar.gz 与 Windows 旧版 zip）
if [[ -f "${BACKUP_DIR}/pi-agent.tar.gz" ]]; then
  echo "[restore] 恢复 ai-service/.pi-agent (tar.gz)..."
  tar -tzf "${BACKUP_DIR}/pi-agent.tar.gz" >/dev/null
  tar -xzf "${BACKUP_DIR}/pi-agent.tar.gz" -C "${REPO_ROOT}/ai-service"
elif [[ -f "${BACKUP_DIR}/pi-agent.zip" ]]; then
  echo "[restore] 恢复 ai-service/.pi-agent (zip)..."
  unzip -o "${BACKUP_DIR}/pi-agent.zip" -d "${REPO_ROOT}/ai-service"
fi

# 4. 恢复 MinIO 数据卷（先校验归档可读，再检查容器是否仍在运行）
if [[ "${SKIP_MINIO}" -eq 0 && -f "${BACKUP_DIR}/minio-data.tar.gz" ]]; then
  echo "[restore] 校验 minio-data.tar.gz 可读性..."
  tar -tzf "${BACKUP_DIR}/minio-data.tar.gz" >/dev/null
  MINIO_RUNNING="$(docker inspect -f '{{.State.Running}}' "${MINIO_CONTAINER}" 2>/dev/null || echo false)"
  if [[ "${MINIO_RUNNING}" == "true" ]]; then
    echo "[restore] 检测到 ${MINIO_CONTAINER} 正在运行；请先执行 'docker compose stop minio' 再恢复 MinIO 数据，或传 --skip-minio 跳过。" >&2
    exit 1
  fi
  echo "[restore] 恢复 MinIO /data..."
  docker run --rm \
    --volumes-from "${MINIO_CONTAINER}" \
    -v "${BACKUP_DIR}:/backup:ro" \
    alpine:3.20 \
    sh -c "find /data -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -xzf /backup/minio-data.tar.gz -C /data"
fi

echo "[restore] 恢复完成。请启动/重启 minio、backend 与 ai-service 以刷新状态与内存缓存。"
