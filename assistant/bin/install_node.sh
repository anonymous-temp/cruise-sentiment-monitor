#!/usr/bin/env bash
# 把官方 Node 24.x 预编译包装到 $CM_ROOT/node（只给 dsh 用，不动系统 Node）。幂等：版本已对就跳过。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; . "$HERE/env.sh"

if [ -x "$CM_NODE_DIR/bin/node" ] && [ "$("$CM_NODE_DIR/bin/node" -v)" = "$NODE_VERSION" ]; then
  echo "node $NODE_VERSION 已安装于 $CM_NODE_DIR"; exit 0
fi
case "$(uname -m)" in x86_64) ARCH=x64;; aarch64) ARCH=arm64;; *) echo "不支持的架构 $(uname -m)"; exit 1;; esac
NAME="node-$NODE_VERSION-linux-$ARCH"
TMP="$(mktemp -d "$CM_ROOT/.node-dl.XXXX")"; trap 'rm -rf "$TMP"' EXIT
BASE="${NODE_DIST:-https://nodejs.org/dist}/$NODE_VERSION"
curl -fsSL -m 600 -o "$TMP/$NAME.tar.xz" "$BASE/$NAME.tar.xz"
curl -fsSL -m 60 -o "$TMP/SHASUMS256.txt" "$BASE/SHASUMS256.txt"
( cd "$TMP" && grep " $NAME.tar.xz\$" SHASUMS256.txt | sha256sum -c - )
tar -xJf "$TMP/$NAME.tar.xz" -C "$TMP"
rm -rf "$CM_NODE_DIR.new"; mv "$TMP/$NAME" "$CM_NODE_DIR.new"
rm -rf "$CM_NODE_DIR.old"; [ -d "$CM_NODE_DIR" ] && mv "$CM_NODE_DIR" "$CM_NODE_DIR.old"
mv "$CM_NODE_DIR.new" "$CM_NODE_DIR"; rm -rf "$CM_NODE_DIR.old"
"$CM_NODE_DIR/bin/node" -v
