#!/usr/bin/env bash
# ResumeFlow 自动备份脚本（Linux / macOS）
#
# 备份内容：
#   1. MySQL 全库热备（mysqldump --single-transaction | gzip）
#   2. ai-service/.pi-agent 模型目录与配置
#   3. MinIO 数据卷（如线上使用云 OSS，可传 --skip-minio 跳过）
#
# 用法：
#   bash scripts/ops/backup.sh
#   bash scripts/ops/backup.sh --skip-minio --out /data/backups --keep-days 30

set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_ROOT="${BACKUP_DIR:-${REPO_ROOT}/backups}"
KEEP_DAYS="${BACKUP_RETENTION_DAYS:-14}"
SKIP_MINIO=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out)
      OUT_ROOT="$2"
      shift 2
      ;;
    --keep-days)
      KEEP_DAYS="$2"
      shift 2
      ;;
    --skip-minio)
      SKIP_MINIO=1
      shift
      ;;
    *)
      echo "未知参数：$1" >&2
      exit 2
      ;;
  esac
done

load_dotenv_defaults() {
  local env_file="$1"
  [[ -f "${env_file}" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
    local key="${line%%=*}"
    local val="${line#*=}"
    # 去掉 key 首尾空白并校验合法变量名，避免 xargs 引号解析或非法标识符报错。
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    # 剥离首尾成对单引号或双引号，兼容 .env 里的 quoted 强密码。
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

TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
TARGET_DIR="${OUT_ROOT}/vitaflow-${TIMESTAMP}"
TMP_DIR="${TARGET_DIR}.tmp.$$"

cleanup_tmp() {
  if [[ -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup_tmp ERR INT TERM

mkdir -p "${TMP_DIR}"
echo "[backup] 开始备份至 ${TARGET_DIR}"

# 1. MySQL 全库逻辑备份（set -o pipefail 保证 mysqldump 失败绝不被 gzip 吞掉）
echo "[backup] 1/3 导出 MySQL (${MYSQL_DATABASE})..."
docker exec -e MYSQL_PWD="${MYSQL_ROOT_PASSWORD}" "${MYSQL_CONTAINER}" \
  mysqldump -uroot \
  --single-transaction \
  --quick \
  --routines \
  --triggers \
  --default-character-set=utf8mb4 \
  "${MYSQL_DATABASE}" \
  | gzip -9 > "${TMP_DIR}/mysql.sql.gz"

# 防止极端空库或异常导出产出空 gzip（空 gzip 头部约 20 字节）
DUMP_BYTES="$(wc -c < "${TMP_DIR}/mysql.sql.gz" | tr -d '[:space:]')"
if [[ "${DUMP_BYTES}" -le 32 ]]; then
  echo "[backup] 错误：mysql.sql.gz 异常过小（${DUMP_BYTES} 字节），中止备份" >&2
  exit 1
fi

# 2. ai-service/.pi-agent 配置目录
if [[ -d "${REPO_ROOT}/ai-service/.pi-agent" ]]; then
  echo "[backup] 2/3 打包 ai-service/.pi-agent..."
  tar -czf "${TMP_DIR}/pi-agent.tar.gz" -C "${REPO_ROOT}/ai-service" .pi-agent
else
  echo "[backup] 2/3 跳过 ai-service/.pi-agent（目录不存在）"
fi

# 3. MinIO 数据卷
if [[ "${SKIP_MINIO}" -eq 0 ]]; then
  if docker inspect "${MINIO_CONTAINER}" >/dev/null 2>&1; then
    echo "[backup] 3/3 打包 MinIO /data..."
    docker run --rm \
      --volumes-from "${MINIO_CONTAINER}:ro" \
      -v "${TMP_DIR}:/backup" \
      alpine:3.20 \
      tar -czf /backup/minio-data.tar.gz -C /data .
  else
    echo "[backup] 3/3 跳过 MinIO（容器 ${MINIO_CONTAINER} 不存在）"
  fi
else
  echo "[backup] 3/3 已按 --skip-minio 跳过 MinIO"
fi

# 生成校验摘要（仅在所有归档成功后原子提交目录）
(
  cd "${TMP_DIR}"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum ./* > SHA256SUMS
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 ./* > SHA256SUMS
  fi
)

mv "${TMP_DIR}" "${TARGET_DIR}"
trap - ERR INT TERM

# 滚动清理过期正式备份目录
if [[ "${KEEP_DAYS}" =~ ^[0-9]+$ ]] && [[ "${KEEP_DAYS}" -gt 0 ]]; then
  find "${OUT_ROOT}" -maxdepth 1 -mindepth 1 -type d -name "vitaflow-*" ! -name "*.tmp.*" -mtime "+${KEEP_DAYS}" -exec rm -rf {} +
fi

echo "[backup] 备份完成：${TARGET_DIR}"
ls -lh "${TARGET_DIR}"
