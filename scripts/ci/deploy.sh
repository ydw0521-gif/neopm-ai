#!/usr/bin/env bash
# 仅部署 AI 后端与队列；数据备份保留在服务器，不归档到 Jenkins。
set -Eeuo pipefail
umask 077
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
: "${DEPLOY_DIR:?请设置持久部署目录}"
: "${AI_APP_IMAGE:?请设置已通过测试的后端镜像}"
case "$DEPLOY_DIR" in /*) ;; *) echo 'DEPLOY_DIR 必须是绝对路径'; exit 1 ;; esac
[[ "$DEPLOY_DIR" != / ]] || { echo '不能使用根目录部署'; exit 1; }
[[ "$AI_APP_IMAGE" =~ ^neopm-ai:[a-zA-Z0-9_.-]+$ ]] || { echo '后端镜像格式无效'; exit 1; }
for tool in docker flock install; do command -v "$tool" >/dev/null; done
docker compose version >/dev/null
mkdir -p "$DEPLOY_DIR"
cd "$DEPLOY_DIR"
# 同一宿主机的分支/重复 Job 共用部署锁，不依赖 Jenkins 额外插件。
exec 9> .jenkins-deploy.lock
flock -w 600 9
test -s .env || { echo '缺少服务器 .env，请按 docs/JENKINS.md 配置'; exit 1; }
chmod 600 .env
# 只取该键最后一次非注释赋值，不 source .env，避免执行部署配置里的任意内容。
dotenv_value() {
  sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=(.*)\$/\2/p" .env | tail -n 1 \
    | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//; s/^"(.*)"$/\1/; s/^'\''(.*)'\''$/\1/'
}
log_source_mode="${LOG_SOURCE_MODE:-docker}"
case "$log_source_mode" in
  docker)
    # override 用 ${DOCKER_SOCKET_GID:?} 引用，空值同样算缺失；提前到这里校验，
    # 失败时部署目录里的 compose 文件尚未被覆盖，服务器状态与本次运行前完全一致。
    [[ "$(dotenv_value DOCKER_SOCKET_GID)" =~ ^[0-9]+$ ]] || {
      echo 'LOG_SOURCE_MODE=docker 需要在服务器 .env 设置 DOCKER_SOCKET_GID（docker.sock 的数字组ID）；用 stat -c %g /var/run/docker.sock 获取。'; exit 1; }
    ;;
  file)
    root_value="$(dotenv_value FILE_LOG_HOST_ROOT)"
    [[ "$root_value" == /* && -d "$root_value" ]] || {
      echo 'LOG_SOURCE_MODE=file 需要 FILE_LOG_HOST_ROOT 指向宿主机已存在的绝对目录。'; exit 1; }
    ;;
  loki) ;;
  *) echo 'LOG_SOURCE_MODE 只支持 docker、loki 或 file'; exit 1 ;;
esac
touch .release.env
release_id="${AI_APP_IMAGE##*:}-$(date -u +%Y%m%dT%H%M%SZ)"
record_dir="$DEPLOY_DIR/releases/$release_id"
mkdir -p "$record_dir" "$DEPLOY_DIR/backups"
# 保存旧镜像配置和 Compose，失败时可审查；不复制密钥。
cp .release.env "$record_dir/previous.release.env"
if [[ -f compose.yaml ]]; then cp compose.yaml "$record_dir/previous.compose.yaml"; fi
install -m 600 "$source_dir/compose.yaml" compose.yaml
export AI_APP_IMAGE
compose_files=(-f "$DEPLOY_DIR/compose.yaml")
if [[ "$log_source_mode" == file || "$log_source_mode" == docker ]]; then
  [[ "${INITIALIZE_OBSERVABILITY:-false}" != true ]] || { echo '直接读取模式无需初始化 Alloy/Loki'; exit 1; }
  mkdir -p deploy
  override_name="compose.$log_source_mode-logs.yml"
  if [[ -f "deploy/$override_name" ]]; then cp "deploy/$override_name" "$record_dir/previous.$override_name"; fi
  install -m 600 "$source_dir/deploy/$override_name" "deploy/$override_name"
  compose_files+=(-f "$DEPLOY_DIR/deploy/$override_name")
fi
printf '%s\n' "$log_source_mode" > "$record_dir/log-source-mode.txt"
compose() {
  docker compose --project-name neopm-ai --env-file "$DEPLOY_DIR/.env" \
    --env-file "$DEPLOY_DIR/.release.env" "${compose_files[@]}" "$@"
}
on_failure() {
  echo '后端发布未完成；未自动回滚数据库。请检查服务器 releases/ 与 backups/。'
  compose ps || true
}
trap on_failure ERR
compose config --quiet
if [[ "${INITIALIZE_OBSERVABILITY:-false}" == true ]]; then
  mkdir -p deploy/observability
  for file in compose.yml config.alloy loki.yml; do
    install -m 644 "$source_dir/deploy/observability/$file" "deploy/observability/$file"
  done
  observability() {
    docker compose --project-name neopm-observability -f "$DEPLOY_DIR/deploy/observability/compose.yml" "$@"
  }
  observability config --quiet
  observability pull
  observability run --rm --no-deps loki -config.file=/etc/loki/config.yml -verify-config=true
  observability run --rm --no-deps alloy validate /etc/alloy/config.alloy
  observability up -d
fi
if [[ "$log_source_mode" == loki ]]; then
  docker network inspect neopm-observability >/dev/null 2>&1 || {
  echo '集中日志网络不存在；首次部署请启用 INITIALIZE_OBSERVABILITY'; exit 1;
  }
fi
compose pull postgres redis
compose up -d --no-build --wait --wait-timeout 180 postgres redis
# 新部署也先备份基础库；已有库备份失败立即终止，不执行迁移。
backup="$DEPLOY_DIR/backups/$release_id.dump"
compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$backup.tmp"
test -s "$backup.tmp"
mv "$backup.tmp" "$backup"
printf '%s\n' "$backup" > "$record_dir/database-backup.txt"
compose run --rm --no-deps migrate
# 迁移已单独成功执行，此处不再依赖旧迁移容器或启动前端。
compose up -d --no-build --no-deps --wait --wait-timeout 180 backend worker alerts maintenance
compose exec -T backend python manage.py shell -c \
  'from django.db import connection; connection.cursor().execute("SELECT 1")'
compose exec -T worker sh -c 'celery -A config inspect ping --destination "celery@$HOSTNAME" --timeout=15'
# 成功后才保存新镜像，保留服务器原 .env 及全部数据卷。
printf 'AI_APP_IMAGE=%s\n' "$AI_APP_IMAGE" > .release.env.tmp
mv .release.env.tmp .release.env
cp .release.env "$record_dir/release.env"
cp compose.yaml "$record_dir/compose.yaml"
if [[ "$log_source_mode" == file || "$log_source_mode" == docker ]]; then cp "deploy/$override_name" "$record_dir/$override_name"; fi
compose ps
echo 'AI 后端发布完成，Web、数据库连接与 Worker ping 已检查。'
