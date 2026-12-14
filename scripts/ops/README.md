# 运维脚本说明（初始化、发版、备份与恢复）

本目录提供 ResumeFlow 的生产初始化、ACR 一键发版与轻量备份/恢复脚本：

- **`init-prod.sh`**：首次装机交互式向导——自动生成 5 组强随机密钥、同步两端 `AI_SERVICE_TOKEN` 与 `REDIS_URL_DOCKER`、引导填入外部凭据（域名/SMTP/AI Key/阿里云 OSS）并完成目录授权与 `chmod 600`。
- **`deploy-acr.sh`**：ECS 一键从阿里云 ACR 内网拉取最新镜像、滚动重启并清理旧镜像。
- **`backup.sh` / `backup.ps1` / `restore.sh`**：覆盖三类核心持久化资产的备份与恢复：

1. **MySQL 全库**（`mysql.sql.gz`）：用户、简历、对话、点数流水、审计日志等全部结构化数据。
2. **AI 模型目录配置**（`pi-agent.tar.gz`）：`ai-service/.pi-agent/` 下的服务商与路由组配置。
3. **MinIO 对象存储**（`minio-data.tar.gz`）：头像、公告图片、AI 对话附图等上传文件（生产改用阿里云 OSS 时可加 `--skip-minio` / `-SkipMinio`）。

## 首次装机初始化（`init-prod.sh`）

在全新 Linux ECS 上克隆仓库后执行：

```bash
bash scripts/ops/init-prod.sh
```

- 已有 `.env` 或 `backend/.env` 时默认拒绝覆盖，防止误清空线上密钥；确需重建时传 `--force`（会自动备份旧文件）。
- 生成的 `.env`、`backend/.env` 与 `ai-service/.pi-agent/models.json` 建议加密留存一份到密码管理器，切勿提交到 Git。

## 阿里云 ACR 一键发版（`deploy-acr.sh`）

在服务器根目录 `.env` 配好 `ACR_REGISTRY`（推荐使用 `-vpc` 内网域名）与 `ACR_NAMESPACE=resumeflow` 后，每次本地推送新镜像到 ACR，在 ECS 执行：

```bash
# 更新全部 3 个服务（ai-service / frontend / backend）
bash scripts/ops/deploy-acr.sh

# 仅更新前端
bash scripts/ops/deploy-acr.sh --services "frontend"
```

## 安全与可靠性特性

- 密码全部通过容器环境变量（`MYSQL_PWD`）传递，不出现在命令行参数中；
- 先写入临时目录 `vitaflow-*.tmp.*`，全部归档且非空校验通过后才原子重命名为正式目录，异常退出自动清理残骸；
- `SHA256SUMS` 统一使用无 BOM UTF-8 + LF 格式，Windows 备份的目录可直接拿到 Linux 上由 `restore.sh` 校验并恢复；
- Linux 下默认 `umask 077`，防止同机其他普通用户读取含敏感数据的备份文件。

## 手动执行备份

Linux / macOS：

```bash
bash scripts/ops/backup.sh
# 若使用云 OSS，跳过 MinIO：
bash scripts/ops/backup.sh --skip-minio --out /data/backups --keep-days 30
```

Windows PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\ops\backup.ps1
```

备份默认落在仓库根目录 `backups/vitaflow-YYYYMMDD-HHMMSS/`（已在 `.gitignore` 忽略，不会入库），默认自动清理 14 天前的旧目录。

## 定时任务示例（Linux crontab）

每天凌晨 03:30 自动备份，输出记入日志：

```cron
30 3 * * * cd /opt/vitaflow && bash scripts/ops/backup.sh --out /data/vitaflow-backups --keep-days 30 >> /var/log/vitaflow-backup.log 2>&1
```

> 建议定期把 `/data/vitaflow-backups` 同步一份到异地对象存储或另一台机器，避免单机磁盘损坏导致备份与数据同时丢失。

## 从备份恢复

恢复前请先停止写入流量（若需同时恢复 MinIO，也请先停止 `minio` 容器）：

```bash
docker compose --profile full stop backend ai-service minio
bash scripts/ops/restore.sh backups/vitaflow-20261206-030000 --yes
# 恢复后重新启动服务：
docker compose --profile full start minio backend ai-service
```

- 默认会在导入前洁净重建数据库（`DROP DATABASE` + `CREATE DATABASE`），防止回滚到旧版本时残留新表导致后续 Alembic 迁移报错；如需保留库中额外表，可追加 `--keep-extra-tables`。

## 运维 Webhook 告警配置

在 `backend/.env` 中配置任意一项即可启用主动告警（飞书 / 钉钉 / 企业微信群机器人或自定义 Webhook）：

```env
ALERT_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/你的机器人token
ALERT_EMAIL=ops@example.com
ALERT_COOLDOWN_SECONDS=1800
```

当后台清扫器步骤报错，或定期对账发现余额不平、计费失败、漏计费、已交付未结算、超时未回收任务时，后端会自动推送提醒到群里（同类型异常默认冷却 30 分钟，发送失败时会自动解除冷却以便重试）。
