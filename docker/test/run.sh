#!/bin/sh
# Run pytest on this checkout inside the hugagent-test-env image (see Dockerfile).
#   docker/test/run.sh [pytest arguments]     default: the whole backend suite
# The sources are copied into the container: bind mounts are many times slower on macOS,
# and tests cannot leave files in the checkout.
set -e
cd "$(dirname "$0")/../.."
[ $# -gt 0 ] || set -- src/backend/tests -n 6 --dist loadfile
git ls-files -z --cached --others --exclude-standard |
  perl -0ne 'chomp; print "$_\0" if -e $_ || -l $_' |
  COPYFILE_DISABLE=1 tar --null -T - -cf - |
  docker run --rm -i --init \
    --cap-add SYS_ADMIN --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
    --entrypoint sh -w /home/tester hugagent-test-env -c '
      mkdir repo && cd repo && tar xf - 2>/dev/null
      # Tooling tests list files with git.
      git init -q && git add -A >/dev/null 2>&1
      # Built by its own job in CI; one test compares it with the Python implementation.
      npm --prefix packages/workbench-protocol ci --no-audit --no-fund >/dev/null 2>&1 &&
        npm --prefix packages/workbench-protocol run build >/dev/null 2>&1 || echo "workbench-protocol build failed" >&2
      export PYTHONPATH="$PWD/src/backend:$PWD"
      exec python -m pytest -o addopts="" -p no:cacheprovider -q --tb=short --timeout=300 "$@"' sh "$@"
