# The perf job's toolchain. The digest fixes Python and libc, and apt reads
# only Debian snapshots the base image's own content dates, so the digest
# alone fixes every package: the counts move only with a commit here.
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# Each `URIs:` line takes the snapshot URL in the comment above it, plus the same archive as of the base's last dpkg
# action, since the base can ship packages newer than its own snapshot; a base that names no snapshot or has no
# dpkg log fails the build. Every source a base package came from is pinned to the installed version, so a sibling
# binary (libc6-dbg, which valgrind needs) matches the base's, and every base package is held and nothing may be
# removed, so apt fails rather than move one.
RUN set -eu \
 && installed="$(tail -n 1 /var/log/dpkg.log | awk '{ gsub(/[-:]/, ""); print $1 "T" $2 "Z" }')" \
 && case "$installed" in [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z) ;; *) exit 3 ;; esac \
 && awk -v installed="$installed" \
        '/^# http:\/\/snapshot\.debian\.org\/archive\//{ snapshot = $2; next } \
         /^URIs:/{ if (snapshot == "") exit 3; sub(/^http:/, "https:", snapshot); at_install = snapshot; \
                   if (!sub(/\/[0-9]+T[0-9]+Z$/, "/" installed, at_install)) exit 3; \
                   print "URIs: " snapshot " " at_install; snapshot = ""; rewritten++; next } \
         { print } END { if (rewritten < 1) exit 3 }' /etc/apt/sources.list.d/debian.sources > /tmp/debian.sources \
 && mv /tmp/debian.sources /etc/apt/sources.list.d/debian.sources \
 && cat /etc/apt/sources.list.d/debian.sources \
 && dpkg-query -W -f '${db:Status-Abbrev} ${binary:Package} ${source:Package} ${Version}\n' > /tmp/installed \
 && awk '$1 == "ii" && !seen[$3 " " $4]++ { printf "Package: src:%s\nPin: version %s\nPin-Priority: 1001\n\n", $3, $4 }' \
        /tmp/installed > /etc/apt/preferences.d/base-packages \
 && test -s /etc/apt/preferences.d/base-packages \
 && awk '$1 == "ii" { print $2 }' /tmp/installed | xargs apt-mark hold > /dev/null \
 && apt-get -o Acquire::Check-Valid-Until=false -o Acquire::Retries=3 update -q \
 && apt-get -o Acquire::Retries=3 install -y -q --no-install-recommends --no-remove valgrind git \
 && rm -rf /var/lib/apt/lists/* \
 && python -m compileall -q /usr/local/lib/python3.14
# The image ships the stdlib without bytecode; compiled once here, a count
# measures imports as an installed Python makes them, not the compiler.
