#!/usr/bin/env bash
# Tests ci-lib.sh with a fixture app. Run: bash templates/test-ci-lib.sh
set -u
unset STAGES CI_MIN_FREE_GB # the caller's choices must not reach the fixture runs
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="$(cd "$here/.." && pwd)/.ci/libtest"
app="$base/app"
fails=0

rm -rf "$base"
mkdir -p "$app/ci" "$base/bin-docker-fail" "$base/elsewhere"
cp "$here/ci-lib.sh" "$app/ci/lib.sh" || {
  echo "FAIL: no template ci-lib.sh"
  exit 1
}
cat >"$app/ci/run.sh" <<'RUN'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ci_init "$@"
ci_stage ok true
ci_stage bad false
ci_full_stage slow true
ci_docker_stage svc true
ci_finish
RUN
printf '#!/bin/sh\nexit 1\n' >"$base/bin-docker-fail/docker"
chmod +x "$base/bin-docker-fail/docker"

check() { # description, command...
  desc="$1"
  shift
  if "$@"; then echo "ok   $desc"; else
    echo "FAIL $desc"
    fails=$((fails + 1))
  fi
}
report() { echo "$app/.ci/latest/report.json"; }
has() { grep -q -- "$1" "$(report)"; }
lacks() { ! grep -q -- "$1" "$(report)"; }
rc() { cat "$base/rc"; }

run() { # runs the given command from another cwd, records its exit code
  rm -rf "$app/.ci"
  (cd "$base/elsewhere" && "$@") >"$base/out.txt" 2>&1
  echo $? >"$base/rc"
}

# 1. fast, from another cwd
run bash "$app/ci/run.sh" --fast
check "fast: exit 1" test "$(rc)" = 1
check "fast: ok pass" has '"name":"ok","status":"pass"'
check "fast: bad fail" has '"name":"bad","status":"fail"'
check "fast: no slow" lacks '"name":"slow"'
check "fast: no svc" lacks '"name":"svc"'
check "fast: mode" has '"mode":"fast"'

# 2. full with docker failing
run env PATH="$base/bin-docker-fail:$PATH" bash "$app/ci/run.sh"
check "full: exit 1" test "$(rc)" = 1
check "full: mode" has '"mode":"full"'
check "full: svc skip" has '"name":"svc","status":"skip"'
check "full: svc reason" has 'docker not running'
check "full: slow pass" has '"name":"slow","status":"pass"'

# 3. STAGES=ok
run env STAGES=ok bash "$app/ci/run.sh" --fast
check "STAGES=ok: exit 0" test "$(rc)" = 0
check "STAGES=ok: ok pass" has '"name":"ok","status":"pass"'
check "STAGES=ok: no bad" lacks '"name":"bad"'

# 4. low disk
run env CI_MIN_FREE_GB=100000 bash "$app/ci/run.sh" --fast
check "low disk: exit 1" test "$(rc)" = 1
check "low disk: ok skipped" has '"name":"ok","status":"skip"'
check "low disk: bad skipped" has '"name":"bad","status":"skip"'
check "low disk: reason" has 'low disk'
check "low disk: no pass" lacks '"status":"pass"'

# 5. artifacts
run bash "$app/ci/run.sh" --fast
check "report.md exists" test -f "$app/.ci/latest/report.md"
check "report.json parses" python3 -c 'import json,sys;json.load(open(sys.argv[1]))' "$(report)"
check "latest is a symlink" test -L "$app/.ci/latest"
check "log file exists" test -f "$app/.ci/latest/ok.log"
check "log path relative" has '"log":".ci/'

# 6. two runs in the same second do not overwrite each other
(cd "$base/elsewhere" && bash "$app/ci/run.sh" --fast) >/dev/null 2>&1
n=$(find "$app/.ci" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ')
check "second run kept the first ($n dirs)" test "$n" -ge 2

# 7. a caller with set -euo pipefail: a multi-command function that fails
# early is a fail, later stages still run
mkdir -p "$base/strict/ci"
cp "$here/ci-lib.sh" "$base/strict/ci/lib.sh"
cat >"$base/strict/ci/run.sh" <<'RUN'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=/dev/null
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ci_init "$@"
multi() {
  false
  echo after
}
ci_stage multi multi
trapper() { trap 'echo bye' EXIT; false; }
trapper0() { trap 'true' EXIT; return 1; }
trapok() { trap 'true' EXIT; true; }
ex3() { exit 3; }
okexit() { exit 0; }
ci_stage trapper trapper
ci_stage trapper0 trapper0
ci_stage trapok trapok
ci_stage ex3 ex3
ci_stage okexit okexit
ci_stage 'q"u\ote' true
ci_skip 'sk"ip' 'why "this" \ that'
ci_stage last true
ci_finish
RUN
(cd "$base/elsewhere" && bash "$base/strict/ci/run.sh" --fast) >"$base/out.txt" 2>&1
echo $? >"$base/rc"
sreport="$base/strict/.ci/latest/report.json"
check "strict: exit 1" test "$(rc)" = 1
check "strict: multi fail" grep -q '"name":"multi","status":"fail"' "$sreport"
check "strict: no 'after' pass" test "$(grep -c 'after' "$base/strict/.ci/latest/multi.log")" = 0
check "strict: trapper fail" grep -q '"name":"trapper","status":"fail"' "$sreport"
check "strict: trapper0 fail" grep -q '"name":"trapper0","status":"fail"' "$sreport"
check "strict: trapok pass" grep -q '"name":"trapok","status":"pass"' "$sreport"
check "strict: ex3 fail" grep -q '"name":"ex3","status":"fail"' "$sreport"
check "strict: okexit pass" grep -q '"name":"okexit","status":"pass"' "$sreport"
check "strict: last still runs" grep -q '"name":"last","status":"pass"' "$sreport"
check "strict: report parses" python3 -c 'import json,sys;json.load(open(sys.argv[1]))' "$sreport"
check "escaping round-trips" python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
s={x["name"]:x for x in d["stages"]}
assert "q\"u\\ote" in s, s.keys()
assert s["sk\"ip"]["reason"]=="why \"this\" \\ that", s["sk\"ip"]
' "$sreport"

# 8. a run that checks nothing fails loudly
nothing='ci: nothing was checked'
run env PATH="$base/bin-docker-fail:$PATH" STAGES=svc bash "$app/ci/run.sh"
check "all skipped: exit 1" test "$(rc)" = 1
check "all skipped: svc skip" has '"name":"svc","status":"skip"'
check "all skipped: says nothing checked" grep -q "$nothing" "$base/out.txt"
run env STAGES=nosuch bash "$app/ci/run.sh" --fast
check "STAGES=nosuch: exit 1" test "$(rc)" = 1
check "STAGES=nosuch: says nothing checked" grep -q "$nothing" "$base/out.txt"
check "STAGES=nosuch: report parses" python3 -c 'import json,sys;json.load(open(sys.argv[1]))' "$(report)"
run env PATH="$base/bin-docker-fail:$PATH" STAGES=ok,svc bash "$app/ci/run.sh"
check "pass + skip: exit 0" test "$(rc)" = 0
check "pass + skip: svc skip" has '"name":"svc","status":"skip"'
check "pass + skip: quiet" test "$(grep -c "$nothing" "$base/out.txt")" = 0

# 9. stages get a TMPDIR inside the run dir; kept on failure, removed on pass
tapp="$base/tmpapp"
mkdir -p "$tapp/ci"
cp "$here/ci-lib.sh" "$tapp/ci/lib.sh"
cat >"$tapp/ci/run.sh" <<RUN
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "\$(dirname "\${BASH_SOURCE[0]}")/lib.sh"
ci_init "\$@"
ci_stage tmp sh -c 'printf "%s\n%s\n%s\n" "\$TMPDIR" "\$TMP" "\$TEMP" >"$base/tmpvars.txt"; test -d "\$TMPDIR" && touch "\$TMPDIR/x"'
ci_stage maybe sh -c 'test -z "\${TMPFAIL:-}"'
ci_finish
RUN
(cd "$base/elsewhere" && bash "$tapp/ci/run.sh" --fast) >"$base/out.txt" 2>&1
echo $? >"$base/rc"
trun="$(cd "$tapp/.ci/latest" && pwd -P)"
check "tmp: exit 0" test "$(rc)" = 0
check "tmp: TMPDIR is <run>/tmp" test "$(sed -n 1p "$base/tmpvars.txt")" = "$trun/tmp"
check "tmp: TMP is <run>/tmp" test "$(sed -n 2p "$base/tmpvars.txt")" = "$trun/tmp"
check "tmp: TEMP is <run>/tmp" test "$(sed -n 3p "$base/tmpvars.txt")" = "$trun/tmp"
check "tmp: removed after a pass" test ! -e "$trun/tmp"
(cd "$base/elsewhere" && TMPFAIL=1 bash "$tapp/ci/run.sh" --fast) >"$base/out.txt" 2>&1
echo $? >"$base/rc"
trun="$(cd "$tapp/.ci/latest" && pwd -P)"
check "tmp fail: exit 1" test "$(rc)" = 1
check "tmp fail: kept for debugging" test -f "$trun/tmp/x"

# 10. GitHub workflow commands (::group::, ::error::) stay at line start
gapp="$base/ghapp"
mkdir -p "$gapp/ci"
cp "$here/ci-lib.sh" "$gapp/ci/lib.sh"
cat >"$gapp/ci/run.sh" <<'RUN'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ci_init "$@"
ci_stage gh printf '::group::inner\nplain\n::endgroup::\n'
ci_finish
RUN
(cd "$base/elsewhere" && bash "$gapp/ci/run.sh" --fast) >"$base/out.txt" 2>&1
check "gh: ::group:: unprefixed" grep -qx '::group::inner' "$base/out.txt"
check "gh: ::endgroup:: unprefixed" grep -qx '::endgroup::' "$base/out.txt"
check "gh: other lines prefixed" grep -qx '\[gh\] plain' "$base/out.txt"

# 11. a | in a stage name or reason does not break the report.md table
papp="$base/pipeapp"
mkdir -p "$papp/ci"
cp "$here/ci-lib.sh" "$papp/ci/lib.sh"
cat >"$papp/ci/run.sh" <<'RUN'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ci_init "$@"
ci_stage 'a|b' true
ci_skip pipe 'x | y'
ci_finish
RUN
(cd "$base/elsewhere" && bash "$papp/ci/run.sh" --fast) >"$base/out.txt" 2>&1
pmd="$papp/.ci/latest/report.md"
check "pipe: reason escaped" grep -qF '| pipe | skip | 0 | x \| y |' "$pmd"
check "pipe: name escaped" grep -qF '| a\|b | pass |' "$pmd"

# 12. a docker that hangs is skipped after CI_DOCKER_TIMEOUT seconds
mkdir -p "$base/bin-docker-hang"
printf '#!/bin/sh\nexec sleep 30\n' >"$base/bin-docker-hang/docker"
chmod +x "$base/bin-docker-hang/docker"
t0="$(date +%s)"
run env PATH="$base/bin-docker-hang:$PATH" CI_DOCKER_TIMEOUT=1 STAGES=ok,svc bash "$app/ci/run.sh"
t1="$(date +%s)"
check "docker hang: exit 0" test "$(rc)" = 0
check "docker hang: svc skip" has '"name":"svc","status":"skip"'
check "docker hang: reason" has 'docker not responding'
check "docker hang: gave up quickly ($((t1 - t0))s)" test "$((t1 - t0))" -lt 10
check "docker hang: no job noise" test "$(grep -c -i 'terminated\|killed' "$base/out.txt")" = 0

if [ "$fails" -eq 0 ]; then
  echo "all ci-lib checks passed"
else
  echo "$fails check(s) failed"
  exit 1
fi
