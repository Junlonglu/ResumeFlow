#!/usr/bin/env bash
# ResumeFlow 生产环境首次初始化向导（Linux ECS）
#
# 功能：
#   1. 自动生成 5 组强随机密钥（JWT / BYOK / AI_SERVICE_TOKEN / MySQL / Redis），
#      并自动同步两端 AI_SERVICE_TOKEN 与 REDIS_URL_DOCKER，避免手填遗漏或不一致。
#   2. 交互式录入域名、管理员邮箱、SMTP 授权码、大模型 API Key 与阿里云 OSS 凭据
#      （敏感项隐藏回显，不落盘日志）。
#   3. 自动创建非 root 容器所需的持久化目录与权限，并将 .env 设为 chmod 600。
#
# 用法：
#   bash scripts/ops/init-prod.sh           # 首次初始化（已有 .env 时自动保护拒绝覆盖）
#   bash scripts/ops/init-prod.sh --force   # 备份现有 .env 后重新生成

set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FORCE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      FORCE=1
      shift
      ;;
    -h|--help)
      sed -n '2,14p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      echo "未知参数：$1" >&2
      exit 2
      ;;
  esac
done

ROOT_ENV="${REPO_ROOT}/.env"
BACKEND_ENV="${REPO_ROOT}/backend/.env"
MODELS_JSON="${REPO_ROOT}/ai-service/.pi-agent/models.json"

if [[ "${FORCE}" -eq 0 ]]; then
  if [[ -f "${ROOT_ENV}" || -f "${BACKEND_ENV}" ]]; then
    echo "[init-prod] 检测到已有 .env 或 backend/.env，为防止误覆盖线上密钥已中止。" >&2
    echo "[init-prod] 如确需重新生成，请追加 --force（脚本会自动先备份旧文件）。" >&2
    exit 1
  fi
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[init-prod] 错误：需要 python3 来生成强随机密钥并安全写入 .env" >&2
  exit 1
fi

gen_secret() {
  python3 -c "import secrets; print(secrets.token_urlsafe(36))"
}

ask() {
  local prompt="$1"
  local default="${2:-}"
  local val=""
  if [[ -n "${default}" ]]; then
    read -r -p "${prompt} [${default}]: " val
    printf '%s' "${val:-${default}}"
  else
    read -r -p "${prompt}: " val
    printf '%s' "${val}"
  fi
}

ask_secret() {
  local prompt="$1"
  local val=""
  read -r -s -p "${prompt}（输入不回显）: " val
  echo >&2
  printf '%s' "${val}"
}

# 幂等写入或替换 .env 中的 KEY=VALUE（支持注释掉的 # KEY=... 原位激活）
# 密钥值通过环境变量 UPSERT_VAL 传递，避免出现在进程命令行参数（ps / /proc/<pid>/cmdline）中
upsert_env() {
  local file="$1"
  local key="$2"
  local val="$3"
  UPSERT_VAL="$val" python3 - "$file" "$key" <<'PY'
import os, re, sys
from pathlib import Path

path = Path(sys.argv[1])
key = sys.argv[2]
val = os.environ["UPSERT_VAL"]
lines = path.read_text(encoding="utf-8").splitlines()

active_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
comment_re = re.compile(rf"^\s*#\s*{re.escape(key)}\s*=")

replaced = False
for i, line in enumerate(lines):
    if active_re.match(line):
        lines[i] = f"{key}={val}"
        replaced = True
        break

if not replaced:
    for i, line in enumerate(lines):
        if comment_re.match(line):
            lines[i] = f"{key}={val}"
            replaced = True
            break

if not replaced:
    lines.append(f"{key}={val}")

path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
}

echo "============================================================"
echo "  ResumeFlow 生产环境配置初始化向导（2C2G + 阿里云 OSS）"
echo "============================================================"
echo

# 1. 收集必须由人工提供的外部配置
DOMAIN="$(ask "1/5 线上主域名（不带 https://，例如 example.com）")"
DOMAIN="${DOMAIN#https://}"
DOMAIN="${DOMAIN#http://}"
DOMAIN="${DOMAIN%/}"
if [[ -z "${DOMAIN}" ]]; then
  echo "[init-prod] 错误：域名不能为空" >&2
  exit 1
fi
CORS_ORIGIN="https://${DOMAIN}"

ADMIN_EMAIL="$(ask "2/5 管理员邮箱（用于后台权限与可选告警）")"
SMTP_HOST="$(ask "3/5 SMTP 服务器地址" "smtp.qq.com")"
SMTP_PORT="$(ask "    SMTP 端口" "465")"
SMTP_USER="$(ask "    SMTP 发件邮箱" "${ADMIN_EMAIL}")"
SMTP_PASS="$(ask_secret "    SMTP 邮箱授权码（可留空稍后填）")"

DEEPSEEK_KEY="$(ask_secret "4/5 大模型 API Key（写入 DEEPSEEK_API_KEY，可留空稍后填）")"

OSS_ENDPOINT="$(ask "5/5 阿里云 OSS 内网 Endpoint" "https://oss-cn-shenzhen-internal.aliyuncs.com")"
OSS_BUCKET="$(ask "    阿里云 OSS Bucket 名称（可留空稍后填）")"
OSS_AK="$(ask_secret "    阿里云 RAM 子账号 AccessKey ID（可留空稍后填）")"
OSS_SK="$(ask_secret "    阿里云 RAM 子账号 AccessKey Secret（可留空稍后填）")"

echo
echo "[init-prod] 正在生成 5 组强随机密钥..."
JWT_SECRET="$(gen_secret)"
BYOK_V1="$(gen_secret)"
AI_TOKEN="$(gen_secret)"
MYSQL_PASS="$(gen_secret)"
REDIS_PASS="$(gen_secret)"
REDIS_DOCKER_URL="redis://:${REDIS_PASS}@redis:6379/0"

# 2. 在临时文件中完成全部写入，确保中途失败不留下半成品配置
ROOT_TMP="${ROOT_ENV}.tmp.$$"
BACKEND_TMP="${BACKEND_ENV}.tmp.$$"

cleanup_tmp() {
  rm -f "${ROOT_TMP}" "${BACKEND_TMP}"
}
trap cleanup_tmp ERR INT TERM

# 3. 基于 .env.example 生成根目录 .env（临时文件）
cp "${REPO_ROOT}/.env.example" "${ROOT_TMP}"
upsert_env "${ROOT_TMP}" "AI_SERVICE_TOKEN" "${AI_TOKEN}"
upsert_env "${ROOT_TMP}" "PI_PROVIDER" "real"
upsert_env "${ROOT_TMP}" "DEEPSEEK_API_KEY" "${DEEPSEEK_KEY}"
upsert_env "${ROOT_TMP}" "PI_FASTAPI_BASE_URL" "http://backend:8000"
upsert_env "${ROOT_TMP}" "WEB_BIND_HOST" "127.0.0.1"
upsert_env "${ROOT_TMP}" "MYSQL_ROOT_PASSWORD" "${MYSQL_PASS}"
upsert_env "${ROOT_TMP}" "REDIS_PASSWORD" "${REDIS_PASS}"
upsert_env "${ROOT_TMP}" "REDIS_URL_DOCKER" "${REDIS_DOCKER_URL}"
upsert_env "${ROOT_TMP}" "CORS_ORIGINS" "${CORS_ORIGIN}"
upsert_env "${ROOT_TMP}" "PDF_RENDER_CONCURRENCY" "1"
chmod 600 "${ROOT_TMP}"

# 4. 基于 backend/.env.example 生成 backend/.env（临时文件）
cp "${REPO_ROOT}/backend/.env.example" "${BACKEND_TMP}"
upsert_env "${BACKEND_TMP}" "APP_ENV" "production"
upsert_env "${BACKEND_TMP}" "APP_DEBUG" "false"
upsert_env "${BACKEND_TMP}" "CORS_ORIGINS" "${CORS_ORIGIN}"
upsert_env "${BACKEND_TMP}" "DB_PASSWORD" "${MYSQL_PASS}"
upsert_env "${BACKEND_TMP}" "REDIS_URL" "redis://:${REDIS_PASS}@127.0.0.1:6379/0"
upsert_env "${BACKEND_TMP}" "JWT_SECRET_KEY" "${JWT_SECRET}"
upsert_env "${BACKEND_TMP}" "BYOK_ENCRYPTION_KEYS" "v1=${BYOK_V1}"
upsert_env "${BACKEND_TMP}" "ADMIN_EMAILS" "${ADMIN_EMAIL}"
upsert_env "${BACKEND_TMP}" "AI_SERVICE_TOKEN" "${AI_TOKEN}"
upsert_env "${BACKEND_TMP}" "SMTP_HOST" "${SMTP_HOST}"
upsert_env "${BACKEND_TMP}" "SMTP_PORT" "${SMTP_PORT}"
upsert_env "${BACKEND_TMP}" "SMTP_USERNAME" "${SMTP_USER}"
upsert_env "${BACKEND_TMP}" "SMTP_PASSWORD" "${SMTP_PASS}"
upsert_env "${BACKEND_TMP}" "SMTP_FROM_EMAIL" "${SMTP_USER}"
upsert_env "${BACKEND_TMP}" "SMTP_FROM_NAME" "ResumeFlow"
upsert_env "${BACKEND_TMP}" "ALERT_EMAIL" "${ADMIN_EMAIL}"
upsert_env "${BACKEND_TMP}" "STORAGE_PROVIDER" "aliyun_oss"
upsert_env "${BACKEND_TMP}" "STORAGE_PUBLIC_URL_MODE" "proxy"
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_ENDPOINT" "${OSS_ENDPOINT}"
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_ACCESS_KEY_ID" "${OSS_AK}"
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_ACCESS_KEY_SECRET" "${OSS_SK}"
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_BUCKET" "${OSS_BUCKET}"
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_PUBLIC_URL" ""
upsert_env "${BACKEND_TMP}" "ALIYUN_OSS_SECURE" "true"
upsert_env "${BACKEND_TMP}" "PDF_RENDER_CONCURRENCY" "1"
chmod 600 "${BACKEND_TMP}"

# 若 --force 且已有旧文件，先时间戳备份再原子替换
STAMP="$(date +%Y%m%d-%H%M%S)"
if [[ -f "${ROOT_ENV}" ]]; then
  cp "${ROOT_ENV}" "${ROOT_ENV}.bak.${STAMP}"
  echo "[init-prod] 已备份旧配置：${ROOT_ENV}.bak.${STAMP}"
fi
if [[ -f "${BACKEND_ENV}" ]]; then
  cp "${BACKEND_ENV}" "${BACKEND_ENV}.bak.${STAMP}"
  echo "[init-prod] 已备份旧配置：${BACKEND_ENV}.bak.${STAMP}"
fi

mv "${ROOT_TMP}" "${ROOT_ENV}"
mv "${BACKEND_TMP}" "${BACKEND_ENV}"
trap - ERR INT TERM

# 5. 创建挂载目录与 models.json 并授权非 root 容器 UID
mkdir -p "${REPO_ROOT}/backend/storage/exports" \
         "${REPO_ROOT}/backend/storage/uploads" \
         "${REPO_ROOT}/backend/logs" \
         "${REPO_ROOT}/ai-service/.pi-agent"

if [[ ! -f "${MODELS_JSON}" && -f "${REPO_ROOT}/ai-service/models.json.example" ]]; then
  cp "${REPO_ROOT}/ai-service/models.json.example" "${MODELS_JSON}"
  echo "[init-prod] 已初始化模型目录示例：${MODELS_JSON}（请按实际模型核对修改）"
fi

if [[ "$(id -u)" -eq 0 ]]; then
  chown -R 10001:10001 "${REPO_ROOT}/backend/storage" "${REPO_ROOT}/backend/logs"
  chown -R 1000:1000 "${REPO_ROOT}/ai-service/.pi-agent"
else
  echo "[init-prod] 提示：当前非 root，请手动执行目录授权："
  echo "  sudo chown -R 10001:10001 ${REPO_ROOT}/backend/storage ${REPO_ROOT}/backend/logs"
  echo "  sudo chown -R 1000:1000 ${REPO_ROOT}/ai-service/.pi-agent"
fi

echo
echo "============================================================"
echo "  初始化完成！"
echo "  已生成密钥配置（均已 chmod 600）："
echo "    - ${ROOT_ENV}"
echo "    - ${BACKEND_ENV}"
echo "  模型目录配置（不含明文密钥）："
echo "    - ${MODELS_JSON}"
echo
echo "  下一步："
echo "    1. 核对 ${MODELS_JSON} 中的模型 ID 与 baseUrl"
echo "    2. 在 ${ROOT_ENV} 配置 ACR_REGISTRY 后拉取镜像并启动生产全栈（避免 2C2G 本机 build OOM）："
echo "       bash scripts/ops/deploy-acr.sh"
echo "    3. 将上述 .env 与 models.json 加密备份到密码管理器（切勿提交进 Git）"
echo "============================================================"
