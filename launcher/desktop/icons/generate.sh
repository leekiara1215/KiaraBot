#!/bin/sh
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
swiftc "$base/render.swift" -o "$work/render"
mkdir "$work/icon.iconset"
for size in 16 32 128 256 512; do
  "$work/render" "$base/icon.svg" "$work/icon.iconset/icon_${size}x${size}.png" "$size"
  double=$((size * 2))
  "$work/render" "$base/icon.svg" "$work/icon.iconset/icon_${size}x${size}@2x.png" "$double"
done
cp "$work/icon.iconset/icon_256x256.png" "$base/icon.png"
iconutil -c icns "$work/icon.iconset" -o "$base/icon.icns"
