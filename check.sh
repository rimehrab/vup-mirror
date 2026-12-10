#!/bin/sh
# Runs inside a Void container: make sure xbps itself can read the merged
# index and sees the version we expect for every package.
set -eu

repo=/work/repo
n=0
while read -r name ver; do
	got=$(xbps-query -i --repository="$repo" -R -p pkgver "$name" || true)
	if [ "$got" != "$ver" ]; then
		echo "xbps reads '$got' for $name, expected $ver" >&2
		exit 1
	fi
	n=$((n + 1))
done < /work/expected.txt

echo "xbps reads all $n packages"
