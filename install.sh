#!/bin/zsh
# Sets up Yomi Sky Dive inside this folder: Python packages, key file, app icon.
# Safe to run again; it never overwrites a key file you already filled in.
set -e
cd "$(dirname "$0")"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "❌ 只支持 Mac"; exit 1
fi

PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v $c >/dev/null 2>&1 && $c -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY=$c; break
  fi
done
if [[ -z "$PY" ]]; then
  echo "❌ 需要 Python 3.10 或更新的版本。到 https://www.python.org/downloads/ 下载安装，再运行一次。"
  exit 1
fi

echo "1/3 安装需要的包（$($PY --version)）……"
[[ -x .venv/bin/python ]] || $PY -m venv .venv
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

echo "2/3 准备 Key 文件……"
if [[ ! -f openrouter.env ]]; then
  (umask 077; cp openrouter.env.example openrouter.env)
fi
chmod 600 openrouter.env

echo "3/3 生成启动图标……"
APP="Yomi Sky Dive.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp launcher/Info.plist "$APP/Contents/Info.plist"
cp launcher/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
cp launcher/SkyDive "$APP/Contents/MacOS/SkyDive"
chmod +x "$APP/Contents/MacOS/SkyDive"

echo
echo "✅ 装好了。接下来："
echo "   1. 运行  open -e openrouter.env  ，填入你自己的 OpenRouter Key，存档"
echo "   2. 系统设置 → 隐私与安全性，给「终端」打开「屏幕录制」和「辅助功能」，再重开终端"
echo "   3. 双击这个文件夹里的 Yomi Sky Dive"
