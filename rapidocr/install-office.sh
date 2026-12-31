#!/bin/bash
set -euo pipefail
unset LD_PRELOAD
# CentOS Stream 10 does not ship LibreOffice. Verify the upstream binaries
# before installing just the offline document filters and their dependencies.
version=26.8.4
arch=$(uname -m)
case "$arch" in
    x86_64) sha=e00f7f0dfcdbe43e7976d0770d9ee8964e7eac656e2d5aebaa46292dbc3a1e9a ;;
    aarch64) sha=e7ab2b4fc8ffbf958c3472f42a782a20212bdd53c03c8aaf4540b70e76610261 ;;
    *) echo "Unsupported CPU: $arch" >&2; exit 1 ;;
esac
microdnf -y --nodocs --setopt=install_weak_deps=0 --disablerepo=extras-common install \
    tar gzip cairo cups-libs fontconfig libSM libXinerama libXrandr nss google-noto-sans-cjk-fonts
microdnf clean all
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
file="LibreOffice_${version}_Linux_${arch/_/-}_rpm.tar.gz"
path="$version/rpm/$arch/$file"
curl -fsSL --proto '=https' --retry 3 --connect-timeout 20 --max-time 300 \
    "https://download.documentfoundation.org/libreoffice/stable/$path" -o office.tar.gz ||
    curl -fsSL --proto '=https' --retry 2 --connect-timeout 20 --max-time 300 \
        "https://downloadarchive.documentfoundation.org/libreoffice/old/$path" -o office.tar.gz
echo "$sha  office.tar.gz" | sha256sum -c -
tar -xzf office.tar.gz --wildcards --strip-components=2 '*/RPMS/*rpm'
rpm -i libobasis26.8-{core,calc,draw,en-US,graphicfilter,images,impress,math,ooofonts,writer,ooolinguistic,xsltfilter}-*.rpm \
    libreoffice26.8-26*.rpm libreoffice26.8-{ure,calc,draw,en-US,impress,math,writer}-*.rpm
ln -s /opt/libreoffice26.8/program/soffice /usr/local/bin/soffice
soffice --headless --version
fc-match ':lang=zh-cn' | grep -i 'Noto'
