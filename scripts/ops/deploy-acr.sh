#!/usr/bin/env bash
# ResumeFlow 阿里云 ACR 镜像拉取与滚动更新脚本（在 ECS 上执行）
#
# 功能：
#   从 ACR（推荐 VPC 内网地址）拉取最新镜像 -> 重命名为 compose 本地镜像名
#   -> 以 2C2G 生产编排滚动重启 -> 清理悬空旧镜像 -> 打印容器健康状态。
#
# 环境变量（可在根目录 .env 中预先配置，运行脚本时免手敲）：
#   ACR_REGISTRY   必填，例如 crpi-xxxx-vpc.cn-shenzhen.personal.cr.aliyuncs.com
#   ACR_NAMESPACE  可选，默认 resumeflow
#
# 用法：
#   bash scripts/ops/deploy-acr.sh                           # 更新全部 3 个应用镜像
#   bash scripts/ops/deploy-acr.sh --services "frontend"     # 仅更新前端
#   bash scripts/ops/deploy-acr.sh --tag v1.0.0              # 指定镜像标签

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE_TAG="latest"
SERVICES="ai-service frontend backend"

require_arg() {
  if [[ "$2" -lt 2 ]]; then
    echo "[deploy-acr] 错误：参数 $1 缺少取值" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --registry)
      require_arg "$1" "$#"
      ACR_REGISTRY="$2"
      shift 2
      ;;
    --namespace)
      require_arg "$1" "$#"
      ACR_NAMESPACE="$2"
      shift 2
      ;;
    --tag)
      require_arg "$1" "$#"
      IMAGE_TAG="$2"
      shift 2
      ;;
    --services)
      require_arg "$1" "$#"
      SERVICES="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,18p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      echo "未知参数：$1" >&2
      exit 2
      ;;
  esac
done

# 从根目录 .env 读取未显式传入的默认值（只读 ACR_*，剥离首尾空白与成对引号）
if [[ -f "${REPO_ROOT}/.env" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    if [[ ${#val} -ge 2 ]]; then
      if [[ "${val:0:1}" == '"' && "${val: -1}" == '"' ]] || [[ "${val:0:1}" == "'" && "${val: -1}" == "'" ]]; then
        val="${val:1:${#val}-2}"
      fi
    fi
    if [[ "$key" == "ACR_REGISTRY" || "$key" == "ACR_NAMESPACE" ]]; then
      if [[ -z "${!key:-}" ]]; then
        export "${key}=${val}"
      fi
    fi
  done < "${REPO_ROOT}/.env"
fi

ACR_REGISTRY="${ACR_REGISTRY:-}"
ACR_NAMESPACE="${ACR_NAMESPACE:-resumeflow}"

if [[ -z "${ACR_REGISTRY}" ]]; then
  echo "[deploy-acr] 错误：请先在根目录 .env 配置 ACR_REGISTRY，或通过 --registry 传入 ACR 域名。" >&2
  echo "  示例：bash scripts/ops/deploy-acr.sh --registry crpi-xxxx-vpc.cn-shenzhen.personal.cr.aliyuncs.com" >&2
  exit 2
fi

cd "${REPO_ROOT}"

read -r -a SERVICE_LIST <<< "${SERVICES}"
for svc in "${SERVICE_LIST[@]}"; do
  case "${svc}" in
    ai-service|frontend|backend) ;;
    *)
      echo "[deploy-acr] 不支持的服务名：${svc}（仅支持 ai-service / frontend / backend）" >&2
      exit 2
      ;;
  esac
done

# 1. 先全部拉取，全部成功后再统一重命名本地 tag，避免中途失败留下半更新状态
for svc in "${SERVICE_LIST[@]}"; do
  remote="${ACR_REGISTRY}/${ACR_NAMESPACE}/${svc}:${IMAGE_TAG}"
  echo "[deploy-acr] 拉取 ${remote} ..."
  docker pull "${remote}"
done

for svc in "${SERVICE_LIST[@]}"; do
  remote="${ACR_REGISTRY}/${ACR_NAMESPACE}/${svc}:${IMAGE_TAG}"
  local_img="vitaflow-${svc}:latest"
  docker tag "${remote}" "${local_img}"
done

# 2. 仅更新非 backend 服务时加 --no-deps，避免意外连带重启上游服务；
#    包含 backend 时保留依赖链以确保 backend-migrate 先执行。
HAS_BACKEND=0
for svc in "${SERVICE_LIST[@]}"; do
  if [[ "${svc}" == "backend" ]]; then
    HAS_BACKEND=1
    break
  fi
done

UP_ARGS=(-d --force-recreate --wait)
if [[ "${HAS_BACKEND}" -eq 0 ]]; then
  UP_ARGS+=(--no-deps)
fi

echo "[deploy-acr] 滚动重启并等待健康检查：${SERVICE_LIST[*]} ..."
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile full up "${UP_ARGS[@]}" "${SERVICE_LIST[@]}"

# 3. 新容器确认健康后再清理悬空旧镜像，保留异常时的回滚余地
echo "[deploy-acr] 清理悬空旧镜像..."
docker image prune -f

echo "[deploy-acr] 当前容器状态："
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile full ps
