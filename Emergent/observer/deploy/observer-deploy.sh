#!/usr/bin/env bash
# 观摩网站后端部署脚本（在生产 VPS 上执行）。
# 用法：bash observer-deploy.sh <git-ref>
# 说明：脚本只做三件事——更新代码、拉起 observer-api、接通主站 /api/observer/ 代理。
#       保留已存在的环境变量和用户数据。随站提供的旧版公开快照按内容校验升级。

set -euo pipefail

REF="${1:-main}"
APP_DIR=/opt/emergent/Emergent
OBS_SRC="$APP_DIR/Emergent/observer"
SNAPSHOT="$OBS_SRC/deploy/public-catalog.json"
DATA_DIR=/opt/emergent/observer-data
CATALOG="$DATA_DIR/public-catalog.json"
INITIAL_CATALOG_SHA=c9c68afc581ecd3adfad6acece742ab924159010bc25317d609d73d95caf6885
VENV_DIR=/opt/emergent/observer-venv
ENV_FILE=/opt/emergent/observer-api.env
UNIT=/etc/systemd/system/observer-api.service
BACKUP_DIR=/root/emergent-backups
NGINX_BACKUP_DIR=/root/nginx-backups
NGINX_VHOST_DIR=/www/server/panel/vhost/nginx
SERVICE=observer-api
PORT=8787
HEALTH="http://127.0.0.1:$PORT/api/observer/health"

step() { echo; echo "===== $* ====="; }
fail() { echo "ERROR: $*" >&2; exit 1; }

python_ok() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

supports_returning() {
  "$1" - <<'PY' >/dev/null 2>&1
import sqlite3
db = sqlite3.connect(":memory:")
db.execute("create table t(a)")
db.execute("insert into t values(1) returning a").fetchone()
PY
}

sqlite_report() {
  "$1" - <<'PY' 2>&1 || echo "sqlite probe failed"
import sqlite3, sys
print("python", sys.version.split()[0], "| sqlite", sqlite3.sqlite_version)
try:
    db = sqlite3.connect(":memory:")
    db.execute("create table t(a)")
    db.execute("insert into t values(1) returning a").fetchone()
    print("has RETURNING:", True, "| module:", sqlite3.__file__)
except Exception as error:
    print("has RETURNING:", False, "|", error, "| module:", sqlite3.__file__)
PY
}

step "1. 服务器环境体检"
cat /etc/redhat-release 2>/dev/null || true
uname -r
nginx -v 2>&1 || true
for candidate in python3.11 python3.12 python3.10 python3.9 python3; do
  command -v "$candidate" >/dev/null 2>&1 || continue
  echo -n "$candidate -> "
  sqlite_report "$candidate"
done
printf 'git repo: '
git -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo "missing $APP_DIR"

step "2. 选择 Python 解释器"
PYTHON=""
for candidate in python3.11 python3.12 python3.10 python3.9 python3; do
  command -v "$candidate" >/dev/null 2>&1 || continue
  python_ok "$candidate" || { echo "$candidate 版本低于 3.10，跳过"; continue; }
  if supports_returning "$candidate"; then
    PYTHON="$candidate"
    echo "选用 $candidate（SQLite 原生支持 RETURNING）"
    break
  fi
  echo "$candidate 的 SQLite 不支持 RETURNING，稍后补 shim"
done

NEED_SHIM=0
if [ -z "$PYTHON" ]; then
  for candidate in python3.11 python3.12 python3.10 python3.9 python3; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    if python_ok "$candidate"; then PYTHON="$candidate"; break; fi
  done
  [ -n "$PYTHON" ] || fail "服务器上没有 Python 3.10 及以上解释器"
  NEED_SHIM=1
  echo "没有原生可用的解释器，改用 $PYTHON + pysqlite3 shim"
fi

step "3. 更新代码到 origin/$REF"
mkdir -p "$BACKUP_DIR"
STAMP=$(date +%Y%m%d-%H%M%S)
if [ -d "$OBS_SRC" ]; then
  tar czf "$BACKUP_DIR/observer-code-$STAMP.tar.gz" -C "$APP_DIR" \
    --exclude='__pycache__' Emergent/observer
  ls -lh "$BACKUP_DIR/observer-code-$STAMP.tar.gz"
  ls -1t "$BACKUP_DIR"/observer-code-*.tar.gz | tail -n +11 | xargs -r rm -f
else
  echo "首次部署：$OBS_SRC 还不存在，跳过备份"
fi

cd "$APP_DIR"
git fetch --all --prune
git checkout -- .
git reset --hard "origin/$REF"
git --no-pager log --oneline -3

step "4. 准备持久数据目录与公开快照"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"
if [ -f "$CATALOG" ]; then
  LIVE_CATALOG_SHA=$(sha256sum "$CATALOG" | cut -d' ' -f1)
  if [ "$LIVE_CATALOG_SHA" = "$INITIAL_CATALOG_SHA" ] && [ -f "$SNAPSHOT" ] && ! cmp -s "$CATALOG" "$SNAPSHOT"; then
    install -m 600 "$CATALOG" "$BACKUP_DIR/observer-catalog-$STAMP.json"
    CATALOG_TEMP=$(mktemp "$DATA_DIR/.public-catalog.XXXXXX")
    install -m 600 "$SNAPSHOT" "$CATALOG_TEMP"
    mv -f -- "$CATALOG_TEMP" "$CATALOG"
    echo "已备份并升级随站提供的公开快照：$CATALOG"
  else
    echo "保留已有公开快照：$CATALOG"
  fi
else
  [ -f "$SNAPSHOT" ] || fail "仓库里没有公开快照：$SNAPSHOT"
  install -m 600 "$SNAPSHOT" "$CATALOG"
  echo "写入初始公开快照：$CATALOG"
fi
echo "sha256: $(sha256sum "$CATALOG" | cut -d' ' -f1)"
ls -l "$DATA_DIR"

step "5. 建立独立虚拟环境并安装依赖"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$PYTHON" -m venv "$VENV_DIR" || {
    echo "venv 创建失败，尝试补装 pip"
    dnf install -y "${PYTHON}-pip" >/dev/null 2>&1 || true
    "$PYTHON" -m venv "$VENV_DIR"
  }
fi
"$VENV_DIR/bin/pip" install -q --upgrade pip
"$VENV_DIR/bin/pip" install -q -r "$OBS_SRC/requirements.txt"

SITE_DIR=$("$VENV_DIR/bin/python" -c 'import site; print(site.getsitepackages()[0])')
if [ "$NEED_SHIM" = 1 ] || ! supports_returning "$VENV_DIR/bin/python"; then
  echo "为虚拟环境安装 pysqlite3 兼容层"
  "$VENV_DIR/bin/pip" install -q pysqlite3-binary
  cat > "$SITE_DIR/sitecustomize.py" <<'PY'
import sys

try:
    import pysqlite3 as _sqlite
    import pysqlite3.dbapi2 as _dbapi2
except Exception:
    pass
else:
    sys.modules["sqlite3"] = _sqlite
    sys.modules["sqlite3.dbapi2"] = _dbapi2
PY
else
  rm -f "$SITE_DIR/sitecustomize.py"
fi

supports_returning "$VENV_DIR/bin/python" || fail "虚拟环境的 SQLite 仍不支持 RETURNING"
sqlite_report "$VENV_DIR/bin/python"

step "6. 写入环境变量文件（不覆盖已有值）"
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
ensure_env() {
  key="$1"
  value="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    echo "保留已有 $key"
  else
    printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
    echo "新增 $key"
  fi
}
ensure_env OBSERVER_SITE_DATA "$DATA_DIR"
ensure_env OBSERVER_PUBLIC_CATALOG "$CATALOG"
ensure_env OBSERVER_SITE_ORIGIN "https://www.cg-fintech.com,https://cg-fintech.com"

step "7. 写入 systemd 服务"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=Observer site API (FastAPI)
After=network.target

[Service]
Type=simple
WorkingDirectory=$OBS_SRC
EnvironmentFile=$ENV_FILE
ExecStart=$VENV_DIR/bin/uvicorn site_server:app --host 127.0.0.1 --port $PORT --workers 1
Restart=always
RestartSec=2
User=root

[Install]
WantedBy=multi-user.target
UNITEOF

systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || true
systemctl restart "$SERVICE"
for _ in $(seq 1 15); do
  systemctl is-active --quiet "$SERVICE" && break
  sleep 2
done
if ! systemctl is-active --quiet "$SERVICE"; then
  journalctl -u "$SERVICE" -n 60 --no-pager || true
  fail "$SERVICE 启动失败"
fi
systemctl status "$SERVICE" --no-pager -n 15 || true

step "8. 本机健康检查"
for _ in $(seq 1 15); do
  curl -fsS "$HEALTH" >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS "$HEALTH" || { journalctl -u "$SERVICE" -n 60 --no-pager || true; fail "健康检查未通过"; }
echo

step "9. 接通主站 Nginx 代理"
CONF=""
for file in $(grep -rl '127\.0\.0\.1:8000' "$NGINX_VHOST_DIR" 2>/dev/null || true); do
  if grep -q 'cg-fintech\.com' "$file"; then CONF="$file"; break; fi
done
if [ -z "$CONF" ]; then
  CONF=$(grep -rl '127\.0\.0\.1:8000' "$NGINX_VHOST_DIR" 2>/dev/null | head -n 1 || true)
fi
[ -n "$CONF" ] || fail "找不到带 /api/ 反向代理的站点配置"
echo "站点配置：$CONF"

mkdir -p "$NGINX_BACKUP_DIR"
cp -a "$CONF" "$NGINX_BACKUP_DIR/$(basename "$CONF").$STAMP"
echo "备份到 $NGINX_BACKUP_DIR/$(basename "$CONF").$STAMP"

cat > /tmp/observer-location.conf <<'NGINXEOF'
location ^~ /api/observer/ {
    client_max_body_size 80m;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_read_timeout 120s;
    proxy_pass http://127.0.0.1:8787;
}
NGINXEOF

python3 - "$CONF" <<'PYEOF'
import pathlib
import re
import sys

conf = pathlib.Path(sys.argv[1])
text = conf.read_text(encoding="utf-8")
if "/api/observer/" in text:
    print("配置里已有 /api/observer/，跳过插入")
    sys.exit(0)

block = pathlib.Path("/tmp/observer-location.conf").read_text(encoding="utf-8").rstrip("\n").split("\n")
pattern = re.compile(r"(?m)^([ \t]*)location\s+\^~\s+/api/\s*\{")


def insert(match):
    indent = match.group(1)
    return "\n".join(indent + line for line in block) + "\n" + match.group(0)


updated, count = pattern.subn(insert, text)
if count == 0:
    print("站点配置里找不到 'location ^~ /api/'")
    sys.exit(2)
conf.write_text(updated, encoding="utf-8")
print("已在 {} 处 /api/ 之前插入 /api/observer/".format(count))
PYEOF

if ! nginx -t; then
  echo "nginx -t 失败，回滚站点配置"
  cp -a "$NGINX_BACKUP_DIR/$(basename "$CONF").$STAMP" "$CONF"
  nginx -t || true
  fail "Nginx 配置检查失败，已恢复原配置"
fi
systemctl reload nginx
echo "Nginx 已重载"

step "10. 通过 Nginx 实测"
PROBE=(curl -sk --resolve "www.cg-fintech.com:443:127.0.0.1")
for _ in $(seq 1 10); do
  code=$("${PROBE[@]}" -o /dev/null -w '%{http_code}' "https://www.cg-fintech.com/api/observer/health" || true)
  [ "$code" = "200" ] && break
  sleep 2
done
echo "/api/observer/health -> $code"

printf '/api/health（原有内容接口） -> '
"${PROBE[@]}" -o /dev/null -w '%{http_code}\n' "https://www.cg-fintech.com/api/health" || true

for path in health public/accounts public/strategies probe/versions session; do
  printf '/api/observer/%s -> ' "$path"
  "${PROBE[@]}" -o /dev/null -w '%{http_code}\n' "https://www.cg-fintech.com/api/observer/$path" || true
done

echo -n "公开账号条数："
"${PROBE[@]}" -sS "https://www.cg-fintech.com/api/observer/public/accounts" \
  | python3 -c 'import json, sys; print(len(json.load(sys.stdin)))' || true

echo -n "探针版本："
"${PROBE[@]}" -sS "https://www.cg-fintech.com/api/observer/probe/versions" || true
echo

step "部署完成"
echo "数据目录：$DATA_DIR"
echo "服务：systemctl status $SERVICE"
