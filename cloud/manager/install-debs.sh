#!/bin/sh
set -eu
export DEBIAN_FRONTEND=noninteractive
lock=/opt/enc/amd64.lock
debs=/run/enc-debs
if [ "${DEPENDENCY_SOURCE:-bundle}" = mirror ]; then
    test -s /run/secrets/apt_sources
    cp /run/secrets/apt_sources /tmp/enc.sources
    # Resolve exclusively against the supplied signed repository.
    if [ -s /run/secrets/apt_key ]; then cp /run/secrets/apt_key /tmp/enc-archive.gpg; chmod 644 /tmp/enc-archive.gpg; fi
    set -- -o Dir::Etc::sourcelist=/tmp/enc.sources -o Dir::Etc::sourceparts=- -o Dir::Etc::netrc=/run/secrets/apt_auth
    if [ -s /run/secrets/apt_ca ]; then
        install -m 644 /run/secrets/apt_ca /tmp/enc-ca.pem
        set -- "$@" -o Acquire::https::CaInfo=/tmp/enc-ca.pem
    fi
    apt-get "$@" update --error-on=any
    apt-get "$@" -y --download-only --no-install-recommends install $(awk '{print $1 "=" $2}' "$lock")
    debs=/var/cache/apt/archives
elif [ "${DEPENDENCY_SOURCE:-bundle}" != bundle ]; then exit 2; fi
for file in "$debs"/*.deb; do
    dpkg-deb -W --showformat='${Package} ${Version} ' "$file"
    sha256sum "$file" | cut -d' ' -f1
done | LC_ALL=C sort > /tmp/enc-resolved
diff -u "$lock" /tmp/enc-resolved
apt-get -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=- --no-install-recommends -y install "$debs"/*.deb
rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb /tmp/enc.sources /tmp/enc-archive.gpg /tmp/enc-ca.pem /tmp/enc-resolved
