#!/usr/bin/env bash
# GitHub 镜像回退：国内服务器直连 GitHub 常出现 TLS 握手中断，
# 这里按 "直连 -> 镜像前缀" 的顺序逐个尝试，成功即返回。
# 可通过 CAHNGGE_GIT_PROXIES（逗号分隔的 URL 前缀）覆盖镜像列表。

CAHNGGE_DEFAULT_GIT_PROXIES="https://gh-proxy.com/,https://ghfast.top/,https://hub.gitmirror.com/,https://ghproxy.net/"

clone_with_mirror() {
  local url="$1"
  local dest="$2"
  shift 2

  local proxies="${CAHNGGE_GIT_PROXIES:-$CAHNGGE_DEFAULT_GIT_PROXIES}"
  local -a candidates=("$url")
  local prefix
  local old_ifs="$IFS"
  IFS=','
  for prefix in $proxies; do
    prefix="${prefix% }"
    prefix="${prefix# }"
    [[ -n "$prefix" ]] && candidates+=("${prefix}${url}")
  done
  IFS="$old_ifs"

  local candidate
  for candidate in "${candidates[@]}"; do
    echo "尝试克隆：$candidate"
    if git clone --depth 1 "$@" "$candidate" "$dest"; then
      [[ "$candidate" != "$url" ]] && echo "已通过镜像克隆成功：$candidate"
      return 0
    fi
    rm -rf -- "$dest"
    echo "该地址不可用，切换下一个。" >&2
  done

  echo "所有地址均克隆失败：$url" >&2
  echo "可用 CAHNGGE_GIT_PROXIES 指定自己的镜像前缀后重试。" >&2
  return 1
}
